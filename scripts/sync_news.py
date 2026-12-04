"""Refresh public NFL RSS data without calling any AI service."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
import json
from pathlib import Path
import re
from xml.etree import ElementTree

import requests

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "public/data"
FEEDS = {
    "RotoWire": "https://www.rotowire.com/rss/news.php?sport=NFL",
    "ESPN": "https://www.espn.com/espn/rss/nfl/news",
    "CBS Sports": "https://www.cbssports.com/rss/headlines/nfl/",
    "ProFootballTalk": "https://profootballtalk.nbcsports.com/feed/",
}
RULES = (
    ("Trade", r"\b(trade[ds]?|trading|trade deadline)\b"),
    ("Injury", r"\b(injur\w*|concussion|questionable|doubtful|ruled out|injured reserve)\b"),
    ("Practice", r"\b(practice[ds]?|participation|limited participant)\b"),
    ("Usage", r"\b(snap share|target share|targets?|workload|carries|depth chart)\b"),
)


def clean(value):
    return " ".join(re.sub(r"<[^>]+>", " ", unescape(value or "")).split())


def normalized(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold().replace("'", "").replace("’", "").replace(".", "")))


def stamp(value):
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).astimezone(timezone.utc).isoformat()


def fetch_feed(feed):
    source, url = feed
    try:
        response = requests.get(url, timeout=18, headers={"User-Agent": "ProphetIQ RSS reader/1.0"})
        response.raise_for_status()
        root = ElementTree.fromstring(response.content)
    except (requests.RequestException, ElementTree.ParseError) as error:
        print(f"{source}: {error}")
        return []
    items = []
    for item in root.findall(".//item"):
        headline = clean(item.findtext("title"))
        body = clean(item.findtext("description"))
        link = (item.findtext("link") or "").strip()
        try:
            published = stamp(item.findtext("pubDate") or "")
        except (TypeError, ValueError, OverflowError):
            continue
        if not headline or not link.startswith(("http://", "https://")):
            continue
        text = f"{headline} {body}".casefold()
        category = next((name for name, pattern in RULES if re.search(pattern, text)), "News")
        items.append({"headline": headline, "body": body, "source": source, "category": category,
                      "publishedAt": published, "url": link})
    print(f"{source}: {len(items)} items")
    return items


def write_if_changed(path, payload):
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if {k: v for k, v in previous.items() if k != "updatedAt"} == payload:
            return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"updatedAt": datetime.now(timezone.utc).isoformat(), **payload},
                                    ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    with ThreadPoolExecutor(max_workers=len(FEEDS)) as pool:
        entries = [item for feed in pool.map(fetch_feed, FEEDS.items()) for item in feed]
    if not entries:
        raise SystemExit("No RSS source returned items. Preserving previously published news.")
    ranking_path = DATA / "rankings.json"
    players = json.loads(ranking_path.read_text(encoding="utf-8")).get("players", []) if ranking_path.exists() else []
    lookup = []
    for player in players:
        if player.get("active") is not True:
            continue
        name = normalized(player.get("name") or "")
        id = player.get("sleeper_id") or player.get("id")
        if id and len(name.split()) >= 2:
            lookup.append((str(id), f" {name} "))
    seen, latest, by_player = set(), [], {}
    for item in sorted(entries, key=lambda entry: entry["publishedAt"], reverse=True):
        headline = normalized(item["headline"])[:48]
        if headline in seen:
            continue
        seen.add(headline)
        text = " " + normalized(item["headline"] + " " + item["body"]) + " "
        matches = sorted({id for id, name in lookup if name in text})
        item["playerIds"] = matches
        if len(latest) < 60:
            latest.append(item)
        for id in matches:
            updates = by_player.setdefault(id, [])
            if len(updates) < 8:
                updates.append(item)
    write_if_changed(DATA / "news.json", {"latest": latest, "byPlayer": by_player})


if __name__ == "__main__":
    main()
