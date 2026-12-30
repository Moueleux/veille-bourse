"""Annonces imprévues : flux officiels libres d'usage + fichiers ouverts GDELT, filtre par thème, sans doublons.

Presse mondiale : The GDELT Project (https://www.gdeltproject.org/), usage libre avec citation.
SEC (documents officiels des sociétés américaines) : lue seulement si SEC_CONTACT est fourni, car elle demande une adresse de contact.
Alpaca (actualité boursière) : lue seulement avec ALPACA_KEY et ALPACA_SECRET.
Flux écarté : BBC (analyse automatique interdite).
"""
from __future__ import annotations

import calendar
import html
import io
import json
import os
import re
import sqlite3
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import feedparser
from dotenv import load_dotenv

import alertes
import retards
from limites import DATA_DIR, http_get

UTC_TZ = timezone.utc
PARIS_TZ = ZoneInfo("Europe/Paris")
NEW_YORK = ZoneInfo("America/New_York")
CACHE_PATH = DATA_DIR / "cache_flux.json"
HEADERS = {"User-Agent": "veille-bourse-collector/1.0 (+personal-research)"}
GDELT_INDEX = "http://data.gdeltproject.org/gdeltv2/lastupdate.txt"
KEEP = timedelta(hours=48)
load_dotenv(DATA_DIR.parent / ".env", override=False)

SEC_FEED = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&count=100&output=atom"
SEC_COMPANIES = "https://www.sec.gov/files/company_tickers.json"
SEC_SIZES = DATA_DIR / "sec_tailles.json"
BIG_COMPANIES = 2500  # this official list is sorted by size: beyond, a company is too small for the liquidity rule
# Agreements, bankruptcy, acquisitions, results, restructuring, impairments, accounts not reliable, control, directors, other events.
SEC_MAJOR = re.compile(r"Item (1\.0[1235]|2\.0[1256]|3\.01|4\.02|5\.0[12]|7\.01|8\.01)")
ALPACA_NEWS = "https://data.alpaca.markets/v1beta1/news"
# Lists, opinions of analysts and explanations: not an event.
_NOT_EVENT = re.compile(
    r"price target|\b(?:maintains|reiterates|initiates|upgrades?|downgrades?)\b.*\b(?:rating|buy|sell|hold|neutral|outperform|overweight|underweight|on)\b|"
    r"\b(?:stocks? (?:moving|to watch)|movers|here's (?:why|how|what)|why .* (?:shares|stock)|options? (?:activity|traders?)|short interest|"
    r"if you (?:had )?invested|what you need to know|preview|insights?|how to|analysts? (?:say|forecast|expect))\b", re.I)

OFFICIAL_FEEDS = {
    "Maison-Blanche": "https://www.whitehouse.gov/news/feed/",
    "Commerce US (USTR)": "https://ustr.gov/rss.xml",
    "Défense US": "https://www.war.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=9&Site=945&max=10",
    "Commission européenne": "https://ec.europa.eu/commission/presscorner/api/rss?language=en",
    "Conseil de l'UE": "https://www.consilium.europa.eu/en/rss/pressreleases.ashx",
    "Diplomatie UK": "https://www.gov.uk/search/news-and-communications.atom?organisations[]=foreign-commonwealth-development-office",
    "Défense UK": "https://www.gov.uk/search/news-and-communications.atom?organisations[]=ministry-of-defence",
    "Kremlin": "http://en.kremlin.ru/events/president/news/feed",
    "NVIDIA": "https://nvidianews.nvidia.com/releases.xml",
}
# Public-domain press: a news outlet, not an official announcement.
PRESS_FEEDS = {"voanews.com": "https://www.voanews.com/api/epiqq"}

_ACTION = (
    r"announc\w*|order(?:s|ed)|sign(?:s|ed)|threat\w*|declar\w*|impos\w*|bans?|banned|halt\w*|suspend\w*|"
    r"resign\w*|oust\w*|assassinat\w*|dies|dead|killed|shot|impeach\w*|coup|warn\w*|vows?|seiz\w*|withdraw\w*|"
    r"approv\w*|reject\w*|deal|agreement|ultimatum|emergency"
)
_LEADER = (
    r"trump|putin|xi jinping|zelensk\w*|macron|netanyahu|von der leyen|khamenei|white house|kremlin|"
    r"president|prime minister|chancellor|supreme leader"
)
_COMPANY = (
    r"nvidia|totalenergies|apple|microsoft|alphabet|google|amazon|meta|tesla|broadcom|tsmc|amd|intel|samsung|"
    r"openai|exxon\w*|chevron|shell|bp|aramco|boeing|coinbase|blackrock|jpmorgan"
)
_COMPANY_ACTION = (
    r"earnings|results|profit|guidance|forecast|acqui\w*|merger|takeover|buyout|bankrupt\w*|layoffs?|recall\w*|"
    r"antitrust|lawsuit|sues?|sued|fined?|probe|investigat\w*|hack\w*|breach|outage|ceo|export|ban(?:s|ned)?|"
    r"halt\w*|cuts?|invest\w*|billion"
)
THEMES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.I))
    for name, pattern in (
        ("droits de douane", r"\b(?:tariffs?|trade war|trade deal|import dut(?:y|ies)|export (?:controls?|curbs?|ban)|embargo)\b"),
        ("sanctions", r"\b(?:sanctions|sanctioned|asset freeze|blacklist\w*)\b"),
        ("guerre", r"\b(?:invasion|invad\w+|air ?strikes?|missiles?|drone (?:attack|strike)s?|ceasefire|truce|"
                   r"(?:naval )?blockade|nuclear (?:weapon|test|strike|site|deal)s?|troops|warships?|declares? war|"
                   r"at war|act of war|war in|strait of hormuz|taiwan strait|martial law)\b"),
        ("énergie", r"\b(?:opec\+?|oil (?:output|supply|exports?|embargo|field|tanker)|pipeline (?:attack|explosion|shut\w*))\b"),
        ("grande entreprise", rf"\b(?:{_COMPANY})\b.*\b(?:{_COMPANY_ACTION})\b|\b(?:{_COMPANY_ACTION})\b.*\b(?:{_COMPANY})\b"),
        # Decisive events, whatever the company: the AIs then find and verify the stock.
        ("entreprise", r"\b(?:to acquire|acquires|takeover (?:bid|offer)|buyout (?:bid|offer|deal)|merger (?:deal|agreement|with)|"
                       r"profit warning|(?:cuts|lowers|slashes|raises|lifts|withdraws) (?:its |full-year |annual |profit |sales )*(?:guidance|outlook|forecast)|"
                       r"fda (?:approv\w+|reject\w+|clears)|files for bankruptcy|chapter 11)\b"),
        ("chef d'État", rf"\b(?:{_LEADER})\b.*\b(?:{_ACTION})\b|\b(?:{_ACTION})\b.*\b(?:{_LEADER})\b"),
    )
)
_NOT_NEWS = re.compile(
    r"\b(?:opinion|editorial|op-ed|analysis|explained|explainer|what to know|podcast|anniversary|review|quiz|"
    r"letters? to the editor|column|movie|film|video game|football|basketball|baseball|soccer|nfl|nba|obituary|"
    r"world war (?:i|ii|1|2|one|two)|civil war (?:reenact|museum)\w*)\b", re.I)
_STOP = set("a an the of in on at to for from by with and or as is are was were be been it its his her their this that "
            "after before over amid into says say said will new us u s".split())


def theme_of(text: str) -> str | None:
    if _NOT_NEWS.search(text):
        return None
    return next((name for name, pattern in THEMES if pattern.search(text)), None)


def _tokens(title: str) -> set[str]:
    # Drop a trailing " - Site name", then keep crude stems (tariffs/tariff, strikes/strike).
    text = re.sub(r"\s+[-|–—]\s+[^-|–—]{2,40}$", "", title.lower())
    return {w[:-1] if len(w) > 4 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", text) if w not in _STOP}


def same_story(a: str, b: str) -> bool:
    x, y = _tokens(a), _tokens(b)
    if not x or not y:
        return False
    shared = len(x & y)
    return shared / len(x | y) >= 0.5 or (shared >= 4 and shared / min(len(x), len(y)) >= 0.75)


def _load_cache() -> dict[str, Any]:
    try:
        return json.loads(CACHE_PATH.read_text())
    except (OSError, ValueError):
        return {}


def item_uid(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.netloc.lower().removeprefix('www.')}{parts.path.rstrip('/')}" + (f"?{parts.query}" if parts.query else "")


def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(text or "")))).strip()


def _fetch_feed(name: str, url: str, official: bool, seen: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    headers = dict(HEADERS)
    if seen.get("etag"):
        headers["If-None-Match"] = seen["etag"]
    if seen.get("modified"):
        headers["If-Modified-Since"] = seen["modified"]
    resp = http_get(f"flux {name}", url, headers=headers, timeout=15)
    if resp.status_code == 304:
        return [], seen
    resp.raise_for_status()
    items = []
    for e in feedparser.parse(resp.content).entries:
        stamp, title, link = e.get("published_parsed") or e.get("updated_parsed"), _clean(e.get("title")), e.get("link")
        if not (stamp and title and link):
            continue
        summary = _clean(e.get("summary"))[:500]
        # An official title is often vague ("Protecting American Workers"): its summary counts too.
        theme = theme_of(f"{title} {summary}" if official else title) or ("communiqué officiel" if official else None)
        # Items without a theme are used to measure the delay of the source, then forgotten.
        if link:
            items.append({"title": title, "url": link, "domain": name, "official": official, "theme": theme,
                          "summary": summary or None, "published": datetime.fromtimestamp(calendar.timegm(stamp), UTC_TZ)})
    return items, {"etag": resp.headers.get("ETag", ""), "modified": resp.headers.get("Last-Modified", "")}


def parse_gdelt(raw: str) -> list[dict[str, Any]]:
    """Keep only articles with an exact publication time: without it the 15-minute rule cannot be checked."""
    items = []
    for line in raw.split("\n"):
        cols = line.split("\t")
        if len(cols) < 27:
            continue
        stamp = re.search(r"<PAGE_PRECISEPUBTIMESTAMP>(\d{14})<", cols[26])
        found = re.search(r"<PAGE_TITLE>(.*?)</PAGE_TITLE>", cols[26])
        if not stamp or not found:
            continue
        title = _clean(html.unescape(found[1]))
        theme = theme_of(title)
        if not theme:
            continue
        try:
            published = datetime.strptime(stamp[1], "%Y%m%d%H%M%S").replace(tzinfo=UTC_TZ)
        except ValueError:
            continue
        items.append({"title": title, "url": cols[4], "domain": cols[3], "official": False, "theme": theme,
                      "summary": None, "published": published})
    return items


def gdelt_titles(raw: str) -> list[tuple[datetime | None, str, str]]:
    """Every title of the file (publication if known, site, title), for the info alerts only."""
    rows = []
    for line in raw.split("\n"):
        cols = line.split("\t")
        found = re.search(r"<PAGE_TITLE>(.*?)</PAGE_TITLE>", cols[26]) if len(cols) >= 27 else None
        if found:
            stamp = re.search(r"<PAGE_PRECISEPUBTIMESTAMP>(\d{14})<", cols[26])
            try:
                at = datetime.strptime(stamp[1], "%Y%m%d%H%M%S").replace(tzinfo=UTC_TZ) if stamp else None
            except ValueError:
                at = None
            rows.append((at, cols[3], _clean(html.unescape(found[1]))))
    return rows


def _fetch_gdelt(seen: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Each 15-minute file is downloaded once only."""
    index = http_get("gdelt", GDELT_INDEX, headers=HEADERS, timeout=15)
    index.raise_for_status()
    url = next(w for w in index.text.split() if w.endswith(".gkg.csv.zip"))
    if url == seen.get("file"):
        return [], seen
    if not url.startswith("http://data.gdeltproject.org/gdeltv2/"):
        raise ValueError("adresse GDELT inattendue")
    resp = http_get("gdelt", url, headers=HEADERS, timeout=40)
    if resp.status_code == 404:
        # The index is sometimes published a few minutes before its file: read the previous one, retry this one later.
        stamp = datetime.strptime(re.search(r"(\d{14})", url)[1], "%Y%m%d%H%M%S") - timedelta(minutes=15)
        url = re.sub(r"\d{14}", f"{stamp:%Y%m%d%H%M%S}", url)
        if url == seen.get("file"):
            return [], seen
        resp = http_get("gdelt", url, headers=HEADERS, timeout=40)
    resp.raise_for_status()
    archive = zipfile.ZipFile(io.BytesIO(resp.content))
    member = archive.infolist()[0]
    if member.file_size > 200_000_000:
        raise ValueError("fichier GDELT anormalement gros")
    raw = archive.read(member).decode("utf-8", "replace")
    try:
        alertes.record(gdelt_titles(raw))
    except Exception as exc:  # an info alert must never stop the monitoring
        print(f"alerte info : {type(exc).__name__}", file=sys.stderr)
    return parse_gdelt(raw), {"file": url}


def _contact() -> str:
    return (os.getenv("SEC_CONTACT") or "").strip()


def _sec_get(url: str, timeout: int = 15) -> Any:
    """The SEC asks robots to introduce themselves with an address, and allows 10 requests per second."""
    resp = http_get("SEC", url, headers={"User-Agent": f"veille-bourse (projet personnel) {_contact()}"}, timeout=timeout)
    resp.raise_for_status()
    return resp


def _sec_sizes() -> dict[str, Any]:
    """Company numbers and symbols of the largest companies, read once a week."""
    try:
        known = json.loads(SEC_SIZES.read_text())
    except (OSError, ValueError):
        known = {}
    if time.time() - known.get("at", 0) > 7 * 86400 and _contact():
        try:
            rows = list(_sec_get(SEC_COMPANIES, 30).json().values())[:BIG_COMPANIES]
            known = {"at": time.time(), "cik": {str(r["cik_str"]): r["ticker"] for r in reversed(rows)}}
            SEC_SIZES.write_text(json.dumps(known))
        except Exception:  # the previous list, or none, is good enough
            pass
    return known


def _sec_public_time(accepted: datetime, summary: str) -> datetime:
    """A report accepted after 5:30 p.m. in New York is made public at 6 a.m. on its filing date, the next working day."""
    filed = re.search(r"Filed:\s*(\d{4}-\d\d-\d\d)", summary)
    if filed and date.fromisoformat(filed[1]) > accepted.astimezone(NEW_YORK).date():
        return datetime.combine(date.fromisoformat(filed[1]), dtime(6), NEW_YORK).astimezone(UTC_TZ)
    return accepted


def parse_sec(raw: bytes, sizes: dict[str, str]) -> list[dict[str, Any]]:
    """8-K reports: the companies too small to be traded here keep no theme, so they only measure the delay."""
    items = []
    for e in feedparser.parse(raw).entries:
        found = re.match(r"8-K(?:/A)? - (.+?) \((\d+)\)", _clean(e.get("title")))
        stamp, link = e.get("updated_parsed"), e.get("link")
        if not (found and stamp and link):
            continue
        name, cik = found[1], str(int(found[2]))
        summary = _clean(e.get("summary"))
        reasons = "; ".join(m.strip() for m in re.findall(r"Item [\d.]+: (.+?)(?= Item |$)", summary) if not m.startswith("Financial Statements"))
        big = not sizes or cik in sizes
        ticker = f" ({sizes[cik]})" if cik in sizes else ""
        items.append({"title": f"{name}{ticker} : {reasons or 'rapport officiel'}", "url": link, "domain": "sec.gov", "official": True,
                      "theme": "société américaine" if big and SEC_MAJOR.search(summary) else None, "summary": summary[:500],
                      "origin": "SEC", "published": _sec_public_time(datetime.fromtimestamp(calendar.timegm(stamp), UTC_TZ), summary)})
    return items


def _fetch_sec(seen: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    return parse_sec(_sec_get(SEC_FEED).content, _sec_sizes().get("cik", {})), seen


def sec_text(url: str, size: int = 1500) -> str | None:
    """First lines of the company's own press release (exhibit 99), otherwise of the report itself."""
    page = _sec_get(url).text
    rows = re.findall(r"<tr.*?</tr>", page, re.S)
    docs = [(m[1], _clean(row)) for row in rows if (m := re.search(r'href="(?:/ix\?doc=)?(/Archives/[^"]+\.html?)"', row))]
    release = next((path for path, text in docs if re.search(r"\bEX-99", text)), None)
    is_release, chosen = bool(release), release or (docs[0][0] if docs else None)
    if not chosen:
        return None
    body = re.sub(r"<(head|script|style|ix:header).*?</\1>", " ", _sec_get(f"https://www.sec.gov{chosen}").text, flags=re.S | re.I)
    text = _clean(body)
    start = re.search(r"\bItem\s*\d\.\d\d", text, re.I)  # a report opens with a long administrative cover page
    if start and not is_release:
        text = text[start.start():]
    return text[:size] or None


def parse_alpaca(rows: list[dict[str, Any]], big: set[str]) -> list[dict[str, Any]]:
    items = []
    for n in rows:
        title, link, symbols = _clean(n.get("headline")), n.get("url"), [str(s) for s in n.get("symbols") or []]
        if not (title and link and n.get("created_at")):
            continue
        theme = None if _NOT_EVENT.search(title) else theme_of(title)
        if not theme and symbols and not _NOT_EVENT.search(title) and not _NOT_NEWS.search(title):
            if not big or any(s in big or s.startswith(("BTC", "ETH")) for s in symbols):
                theme = "actualité boursière"
        about = f" [symboles cités : {', '.join(symbols[:5])}]" if symbols else ""
        items.append({"title": title, "url": link, "domain": urlsplit(link).netloc.removeprefix("www."), "official": False, "theme": theme,
                      "summary": (_clean(n.get("summary"))[:400] + about).strip() or None, "origin": "Alpaca",
                      "published": datetime.fromisoformat(n["created_at"].replace("Z", "+00:00"))})
    return items


def _fetch_alpaca(seen: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    resp = http_get("Alpaca", ALPACA_NEWS, params={"limit": 50, "sort": "desc", "include_content": "false"}, timeout=15,
                    headers={"APCA-API-KEY-ID": os.environ["ALPACA_KEY"].strip(), "APCA-API-SECRET-KEY": os.environ["ALPACA_SECRET"].strip()})
    resp.raise_for_status()
    return parse_alpaca(resp.json().get("news") or [], set(_sec_sizes().get("cik", {}).values())), seen


def active_sources() -> dict[str, bool]:
    """Sources that need a setting from the owner."""
    return {"SEC": bool(_contact()), "Alpaca": all((os.getenv(k) or "").strip() for k in ("ALPACA_KEY", "ALPACA_SECRET"))}


def collect_news() -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    """Return what each source gave (a source in error is absent) and the errors."""
    cache = _load_cache()
    jobs = {"gdelt": lambda: _fetch_gdelt(cache.get("gdelt", {}))}
    for feeds, official in ((OFFICIAL_FEEDS, True), (PRESS_FEEDS, False)):
        for name, url in feeds.items():
            jobs[name] = lambda n=name, u=url, o=official: _fetch_feed(n, u, o, cache.get(n, {}))
    active = active_sources()
    for name, fetch in (("SEC", _fetch_sec), ("Alpaca", _fetch_alpaca)):
        if active[name]:
            jobs[name] = lambda n=name, f=fetch: f(cache.get(n, {}))
    given: dict[str, list[dict[str, Any]]] = {}
    errors: list[str] = []
    with ThreadPoolExecutor(6) as pool:
        futures = {name: pool.submit(job) for name, job in jobs.items()}
        for name, future in futures.items():
            try:
                found, cache[name] = future.result()
                given[name] = [{"origin": name, **i} for i in found]
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}: {str(exc)[:160]}")
    CACHE_PATH.parent.mkdir(exist_ok=True)
    CACHE_PATH.write_text(json.dumps(cache))
    return given, errors


def measure(conn: sqlite3.Connection, given: dict[str, list[dict[str, Any]]], now: datetime) -> None:
    for name, items in given.items():
        retards.record(conn, name, [(item_uid(i["url"]), i["published"]) for i in items], now)


def store_news(conn: sqlite3.Connection, items: list[dict[str, Any]], now: datetime) -> tuple[int, int]:
    """Store each article once and attach retellings to the first article. Returns (new stories, duplicates).

    A story takes the EARLIEST known publication time, so a retelling never makes old news look fresh.
    """
    iso = lambda d: d.astimezone(UTC_TZ).replace(microsecond=0).isoformat()
    since = iso(now - KEEP)
    conn.execute("DELETE FROM news_items WHERE published_at_utc < ? AND id NOT IN "
                 "(SELECT duplicate_of FROM news_items WHERE duplicate_of IS NOT NULL AND published_at_utc >= ?)", (since, since))
    stories = [dict(r) for r in conn.execute("SELECT * FROM news_items WHERE duplicate_of IS NULL")]
    new = duplicates = 0
    for it in sorted(items, key=lambda i: i["published"]):
        if not it["theme"] or not now - KEEP <= it["published"] <= now:
            continue
        uid = item_uid(it["url"])
        origin = it.get("origin") or it["domain"]
        if conn.execute("SELECT 1 FROM news_items WHERE item_uid = ?", (uid,)).fetchone():
            duplicates += 1
            continue
        published = iso(it["published"])
        head = next((s for s in stories if same_story(s["title"], it["title"])), None)
        cur = conn.execute(
            """INSERT INTO news_items (item_uid, title, url, domain, official, theme, summary, published_at_utc,
                                       first_seen_utc, duplicate_of, origin, n_sources) VALUES (?,?,?,?,?,?,?,?,?,?,?,1)""",
            (uid, it["title"], it["url"], it["domain"], int(it["official"]), it["theme"], it["summary"], published,
             iso(now), head["id"] if head else None, origin),
        )
        if head is None:
            stories.append({"id": cur.lastrowid, "title": it["title"]})
            new += 1
            continue
        duplicates += 1
        conn.execute(
            """UPDATE news_items SET published_at_utc = MIN(published_at_utc, ?), official = MAX(official, ?),
                 n_sources = (SELECT COUNT(DISTINCT domain) FROM news_items WHERE id = ? OR duplicate_of = ?),
                 origin = CASE WHEN COALESCE(origin, 'gdelt') = 'gdelt' THEN ? ELSE origin END
               WHERE id = ?""",
            (published, int(it["official"]), head["id"], head["id"], origin, head["id"]),
        )
    conn.commit()
    return new, duplicates


def label_of(row: Any) -> str:
    """Separate statistics by reliability of the source."""
    if row["official"]:
        return "imprévue officielle"
    return "imprévue recoupée" if row["n_sources"] >= 2 else "imprévue source unique"


def paris(iso_utc: str) -> str:
    return datetime.fromisoformat(iso_utc).astimezone(PARIS_TZ).strftime("%Y-%m-%d %H:%M %Z")
