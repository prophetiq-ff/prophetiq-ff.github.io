"""Cache FantasyCalc player and pick values for each supported dynasty format."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import product
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen

URL = "https://api.fantasycalc.com/values/current"
FORMATS = tuple(product((1, 2), ("0.5", "1"), ("none", "te+", "te++")))


def format_key(qbs, ppr, tep):
    return f"{qbs}:{ppr}:{tep}"


def fetch_format(qbs, ppr, tep):
    params = urlencode(dict(isDynasty="true", numQbs=qbs, numTeams=12, ppr=ppr, tep=tep))
    request = Request(URL + "?" + params, headers={"User-Agent": "ProphetIQ/1.0"})
    with urlopen(request, timeout=15) as response:
        data = json.load(response)
    if not isinstance(data, list):
        raise ValueError("invalid value feed")
    return data


def dynasty_snapshot(previous, normalize, *, sleeper_ids=None, espn_ids=None, now=None):
    now = now or datetime.now(timezone.utc)
    sleeper_ids, espn_ids = sleeper_ids or {}, espn_ids or {}
    old_formats = previous.get("formats", {})
    assets = dict(previous.get("assets", {}))

    def refresh(params):
        key = format_key(*params)
        prior = old_formats.get(key)
        if prior:
            try:
                if now - datetime.fromisoformat(prior["checkedAt"]) < timedelta(hours=3):
                    return key, prior, {}
            except (KeyError, TypeError, ValueError):
                pass
        try:
            values, ranks, metadata = {}, {}, {}
            for row in fetch_format(*params):
                player, value = row["player"], row["value"]
                if not isinstance(value, int) or value < 0 or not player.get("name") or not player.get("position"):
                    continue
                asset_id = str(player["id"])
                position = player["position"]
                sleeper = str(player.get("sleeperId") or "")
                espn = str(player.get("espnId") or "")
                canonical = sleeper_ids.get(sleeper) or espn_ids.get(espn) or normalize(player["name"])
                metadata[asset_id] = {
                    "name": player["name"], "position": position,
                    "kind": "pick" if position == "PICK" else "player",
                    "playerId": None if position == "PICK" else canonical,
                    "sleeperId": sleeper or None, "espnId": espn or None,
                    "team": player.get("maybeTeam"), "age": player.get("maybeAge"),
                }
                values[asset_id] = value
                rank = row.get("overallRank")
                if key == "1:1:none" and isinstance(rank, int):
                    ranks[asset_id] = rank
            if len(values) < 100 or not any(asset["kind"] == "pick" for asset in metadata.values()):
                raise ValueError("incomplete player or pick data")
            return key, {"checkedAt": now.isoformat(), "values": values, "ranks": ranks}, metadata
        except (OSError, ValueError, TypeError, KeyError) as error:
            print(f"FantasyCalc dynasty {key} unavailable ({type(error).__name__})")
            return key, prior, {}

    with ThreadPoolExecutor(max_workers=4) as executor:
        formats = {}
        for key, snapshot, metadata in executor.map(refresh, FORMATS):
            if snapshot:
                formats[key] = snapshot
                assets.update(metadata)
    included = {asset_id for snapshot in formats.values() for asset_id in snapshot["values"]}
    return {"formats": formats, "assets": {key: value for key, value in assets.items() if key in included}}
