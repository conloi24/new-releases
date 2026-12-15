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
TOP_N = 15                 # "Top picks" per section; everything else is collapsed
MAX_PAGES = 25             # 20 results per page, so 500 per query

# TMDB genre IDs to leave out. Documentary (99) and Animation (16) are kept.
EXCLUDE_MOVIE_GENRES = {10770}                     # TV Movie
EXCLUDE_TV_GENRES = {10762, 10763, 10764, 10767}   # Kids, News, Reality, Talk

# US theatrical release types: 2 = limited, 3 = wide
THEATRICAL_TYPES = "2|3"

# Streaming services (TMDB watch-provider IDs, US region)
PROVIDERS = {
    8: "Netflix", 9: "Prime Video", 337: "Disney+", 15: "Hulu",
    1899: "Max", 350: "Apple TV+", 386: "Peacock", 531: "Paramount+",
}

# TV networks and streamers (TMDB network IDs)
NETWORKS = {
    6: "NBC", 2: "ABC", 16: "CBS", 19: "FOX", 71: "The CW",
    49: "HBO", 3186: "Max", 67: "Showtime", 88: "FX", 174: "AMC",
    318: "Starz", 80: "Adult Swim", 47: "Comedy Central", 68: "TBS",
    41: "TNT", 30: "USA Network", 1267: "Freeform", 2076: "Paramount Network",
    77: "Syfy", 213: "Netflix", 1024: "Prime Video", 453: "Hulu",
    2739: "Disney+", 2552: "Apple TV+", 3353: "Peacock", 4330: "Paramount+",
}

# ----------------------------------------------------------------------------
KEY = os.environ.get("TMDB_API_KEY", "").strip()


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
def _add(items, r, tag, kind, exclude):
    if set(r.get("genre_ids") or []) & exclude:
        return
    if not r.get("poster_path") or not (r.get("overview") or "").strip():
        return  # empty placeholder entries
    title = r.get("title") if kind == "movie" else r.get("name")
    date = r.get("release_date") if kind == "movie" else r.get("first_air_date")
    if not title or not date:
        return
    item = items.setdefault(r["id"], {
        "id": r["id"], "title": title, "date": date, "year": date[:4],
        "popularity": round(r.get("popularity") or 0, 1), "tags": [],
    })
    if tag and tag not in item["tags"]:
        item["tags"].append(tag)


def collect_movies(start, end):
    items = {}
    common = dict(language="en-US", with_original_language=LANGUAGE,
                  include_adult="false", sort_by="popularity.desc")
    print("Movies: US theatrical releases")
    for r in fetch_all("/discover/movie", region=REGION,
                       with_release_type=THEATRICAL_TYPES,
                       **{"release_date.gte": start, "release_date.lte": end}, **common):
        _add(items, r, "Theatrical", "movie", EXCLUDE_MOVIE_GENRES)
    print("  %d so far" % len(items))
    print("Movies: on a major US streamer")
    for r in fetch_all("/discover/movie", watch_region=REGION,
                       with_watch_providers="|".join(map(str, PROVIDERS)),
                       with_watch_monetization_types="flatrate",
                       **{"primary_release_date.gte": start, "primary_release_date.lte": end},
                       **common):
        _add(items, r, "Streaming", "movie", EXCLUDE_MOVIE_GENRES)
    print("  %d total" % len(items))
    return list(items.values())


def collect_tv(start, end):
    items = {}
    common = dict(language="en-US", with_original_language=LANGUAGE,
                  sort_by="popularity.desc",
                  **{"first_air_date.gte": start, "first_air_date.lte": end})
    print("TV: US networks and streamers")
    for r in fetch_all("/discover/tv", with_networks="|".join(map(str, NETWORKS)), **common):
        _add(items, r, None, "tv", EXCLUDE_TV_GENRES)
    print("  %d so far" % len(items))
    print("TV: on a major US streamer")
    for r in fetch_all("/discover/tv", watch_region=REGION,
                       with_watch_providers="|".join(map(str, PROVIDERS)),
                       with_watch_monetization_types="flatrate", **common):
        _add(items, r, None, "tv", EXCLUDE_TV_GENRES)
    print("  %d total" % len(items))
    return list(items.values())


def verify_ids():
    """Print what each configured ID means so wrong IDs are easy to spot in the log."""
    print("Streaming providers:")
    try:
        known = {p["provider_id"]: p["provider_name"]
                 for p in api("/watch/providers/movie", watch_region=REGION).get("results", [])}
    except TMDBError:
        known = {}
    for pid, label in PROVIDERS.items():
        actual = known.get(pid, "NOT FOUND")
        flag = "" if actual != "NOT FOUND" else "   <-- check this ID"
        print("  %-5s %-12s -> TMDB says: %s%s" % (pid, label, actual, flag))
    print("TV networks:")
    for nid, label in NETWORKS.items():
        try:
            actual = api("/network/%d" % nid).get("name", "?")
        except TMDBError:
            actual = "NOT FOUND"
        flag = "" if actual.lower() == label.lower() else "   <-- differs from my label"
        print("  %-5s %-18s -> TMDB says: %s%s" % (nid, label, actual, flag))


# ----------------------------------------------------------------------------
# Page
# ----------------------------------------------------------------------------
CSS = """
:root{color-scheme:light dark;--bg:#fafaf8;--fg:#1c1c1a;--mut:#6b6b66;--line:#e3e2dc;--card:#fff;--acc:#b4402b}
@media(prefers-color-scheme:dark){:root{--bg:#161615;--fg:#ececea;--mut:#9a9a94;--line:#2c2c2a;--card:#1e1e1c;--acc:#e8826c}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:760px;margin:0 auto;padding:20px 16px 60px}
h1{font-size:1.5rem;margin:.2em 0}
.sub{color:var(--mut);font-size:.9rem;margin:0 0 20px}
details.month{background:var(--card);border:1px solid var(--line);border-radius:12px;margin:14px 0;padding:0 16px}
details.month>summary{font-size:1.15rem;font-weight:600;padding:14px 0;cursor:pointer}
details.month>summary span{color:var(--mut);font-weight:400;font-size:.9rem;margin-left:8px}
h3{font-size:.8rem;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);margin:18px 0 6px}
ul{list-style:none;margin:0;padding:0}
li{padding:9px 0;border-top:1px solid var(--line)}
li:first-child{border-top:0}
.t{font-weight:600}.y{color:var(--mut)}
.meta{display:block;font-size:.85rem;color:var(--mut);margin-top:2px}
.meta a{color:var(--acc);text-decoration:none;margin-right:10px}
.tag{font-size:.72rem;border:1px solid var(--line);border-radius:99px;padding:1px 8px;margin-left:6px;color:var(--mut)}
.have{color:#2e7d4f;border-color:#2e7d4f}
details.more{margin:6px 0 14px}
details.more>summary{cursor:pointer;color:var(--acc);font-size:.9rem;padding:6px 0}
.empty{color:var(--mut);font-size:.9rem}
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
    tags = "".join('<span class="tag">%s</span>' % e(t) for t in item["tags"])
    if item["id"] in have:
        tags += '<span class="tag have">on your list</span>'
    return ('<li><span class="t">%s</span> <span class="y">(%s)</span>%s'
            '<span class="meta">%s &middot; <a href="https://www.google.com/search?q=%s">Search</a>'
            '<a href="%s">TMDB</a></span></li>'
            % (e(item["title"]), e(item["year"]), tags, _fmt_date(item["date"]), q, tmdb))


def _section(title, items, kind, have):
    out = ["<h3>%s (%d)</h3>" % (title, len(items))]
    if not items:
        out.append('<p class="empty">Nothing found.</p>')
        return "".join(out)
    items = sorted(items, key=lambda i: (-i["popularity"], i["title"].lower()))
    top, rest = items[:TOP_N], items[TOP_N:]
    out.append("<ul>%s</ul>" % "".join(_row(i, kind, have) for i in top))
    if rest:
        out.append('<details class="more"><summary>Everything else (%d)</summary><ul>%s</ul></details>'
                   % (len(rest), "".join(_row(i, kind, have) for i in rest)))
    return "".join(out)


def render():
    have_movies, have_tv = load_my_list()
    months = sorted(DATA_DIR.glob("????-??.json"), reverse=True)
    blocks = []
    for n, f in enumerate(months):
        d = json.loads(f.read_text())
        ym = f.stem
        label = "%s %s" % (calendar.month_name[int(ym[5:])], ym[:4])
        blocks.append(
            '<details class="month"%s><summary>%s<span>%d movies &middot; %d shows</span></summary>%s%s</details>'
            % (" open" if n == 0 else "", label, len(d["movies"]), len(d["tv"]),
               _section("Movies", d["movies"], "movie", have_movies),
               _section("TV series", d["tv"], "tv", have_tv)))
    if not blocks:
        blocks.append('<p class="empty">No reports yet.</p>')
    page = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>New releases</title><style>%s</style></head><body><main>'
            '<h1>New releases</h1><p class="sub">English-language movies and new series, by release month. '
            'Sorted by TMDB popularity; "Everything else" holds the rest.</p>%s</main></body></html>'
            % (CSS, "".join(blocks)))
    DOCS_DIR.mkdir(exist_ok=True)
    (DOCS_DIR / "index.html").write_text(page, encoding="utf-8")
    print("Page rebuilt from %d month(s)." % len(months))


# ----------------------------------------------------------------------------
def main():
    if "--render-only" in sys.argv:
        render()
        return
    if not KEY:
        raise SystemExit("TMDB_API_KEY is not set.")
    ym = os.environ.get("REPORT_MONTH", "").strip() or previous_month()
    start, end = month_range(ym)
    print("Report month: %s (%s to %s)\n" % (ym, start, end))
    try:
        verify_ids()
        print()
        movies = collect_movies(start, end)
        tv = collect_tv(start, end)
    except TMDBError as e:
        raise SystemExit("ERROR: %s" % e)
    if not movies and not tv:
        raise SystemExit("ERROR: nothing came back for %s - something is probably wrong." % ym)
    DATA_DIR.mkdir(exist_ok=True)
    (DATA_DIR / ("%s.json" % ym)).write_text(
        json.dumps({"month": ym, "movies": movies, "tv": tv}, indent=1), encoding="utf-8")
    print("\nSaved %d movies and %d TV series for %s." % (len(movies), len(tv), ym))
    render()


if __name__ == "__main__":
    main()
