"""Refresh source ranks for the published ProphetIQ board."""
from datetime import date, datetime, timedelta, timezone
import json
import math
import re
from statistics import pstdev
import unicodedata
from zoneinfo import ZoneInfo

import nflreadpy as nfl
import requests

from sync_news import DATA, ROOT, write_if_changed
from matchup_ratings import ratings
from player_trends import player_trends
from rankings_schedule import schedule_weather
from ingest.game_pace import refresh_pace
from ingest.dynasty_trade import dynasty_snapshot

CALC = "https://api.fantasycalc.com/values/current?isDynasty=false&numQbs=1&numTeams=12&ppr=1&tep=none"
SKILL = {"QB", "RB", "WR", "TE"}
ROSTERED = {"ACT", "RES", "PUP", "RSN", "DEV", "IR", "NFI", "PS", "E14"}
RELEASED = {"CUT", "INA", "NWT", "RFA", "TRC", "TRD", "TRL", "TRT", "UFA", "RSR"}
WEIGHTS = {"fantasyProsEcr": .4, "fantasyCalcRank": .3, "espn": .2, "sleeper": .1}


def get(url, **kwargs):
    response = requests.get(url, timeout=25, **kwargs)
    response.raise_for_status()
    return response


def rank(value, maximum=math.inf):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and 0 < value <= maximum else None


def refresh(players, field, loader):
    try:
        values = loader()
        matched = sum(player.get(field) != values.get(player.get("id")) for player in players if player["id"] in values)
        if not any(player["id"] in values for player in players):
            raise ValueError("no ranks matched the player board")
        for player in players:
            if player["id"] in values:
                player[field] = values[player["id"]]
            else:
                player.pop(field, None)
        print(f"{field}: {matched} changed ranks")
        return True
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        print(f"{field}: keeping prior ranks ({error})")
        return False


ALIASES_PATH = ROOT / "data/player-aliases.json"
ALIASES = json.loads(ALIASES_PATH.read_text(encoding="utf-8-sig")) if ALIASES_PATH.exists() else {}


def normalize(name):
    text = unicodedata.normalize("NFKD", str(name or "").casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"[^a-z0-9]+", " ", re.sub(r"[.'’]", "", text)).strip()
    text = re.sub(r" (jr|sr|ii|iii|iv|v)$", "", text)
    return ALIASES.get(text, text)


def rollover_week(week, schedule, now):
    """Advance past a Monday game whose result is delayed in the schedule."""
    today = now.astimezone(ZoneInfo("America/Los_Angeles")).date()
    regular_games = [game for game in schedule if game["game_type"] == "REG"]
    for game in regular_games:
        if game["week"] != week or game["result"] is not None or not game.get("gameday"):
            continue
        played_on = date.fromisoformat(str(game["gameday"]))
        if played_on.weekday() == 0 and timedelta(0) < today - played_on <= timedelta(days=7):
            return min((game["week"] for game in regular_games if game["week"] > week), default=week)
    return week


def season_context(previous, now):
    season = int(previous.get("season") or now.year)
    week = int(previous.get("week") or 19)
    try:
        season = int(nfl.get_current_season())
        week = int(nfl.get_current_week())
        schedule = nfl.load_schedules([season]).to_dicts()
        regular = [game for game in schedule if game["game_type"] == "REG"]
        today = now.astimezone(ZoneInfo("America/Los_Angeles")).date()
        if regular and (
            today < min(date.fromisoformat(str(game["gameday"])) for game in regular)
            or today > max(date.fromisoformat(str(game["gameday"])) for game in regular)
        ):
            week = max(week, 19)
        return season, rollover_week(week, schedule, now), schedule
    except Exception as error:
        print(f"Week lookup: keeping prior season context ({error})")
        return int(previous.get("season") or season), int(previous.get("week") or week), []


def rookie_class(players, ids, previous_year, undrafted_team_ids):
    try:
        picks = nfl.load_draft_picks()
        year = int(picks["season"].max())
        if previous_year and year < previous_year:
            return previous_year
        picks = picks.filter(picks["season"] == year).to_dicts()
    except Exception as error:
        print(f"Draft picks: keeping prior class ({error})")
        return previous_year

    by_id = {player["id"]: player for player in players}
    by_sleeper = {str(player["sleeper_id"]): player for player in players if player.get("sleeper_id")}
    crosswalk = {row["gsis_id"]: str(row["sleeper_id"]) for row in ids
                 if row.get("gsis_id") and row.get("sleeper_id")}
    for player in players:
        # Hold the existing class between the end of the season and the next draft.
        returning = player.get("rookieClassYear") == year and player.get("isRookie")
        player.update(isRookie=bool(returning or player["id"] in undrafted_team_ids),
                      rookieClassYear=year if returning or player["id"] in undrafted_team_ids else None,
                      draftRound=None, draftPick=None)
    for pick in picks:
        name, pos = pick.get("pfr_player_name"), pick.get("position")
        if not name or pos not in SKILL:
            continue
        player = by_sleeper.get(crosswalk.get(pick.get("gsis_id"))) or by_id.get(normalize(name))
        if player is None:
            continue
        player.update(isRookie=True, rookieClassYear=year, draftRound=pick["round"],
                      draftPick=pick["pick"], college=pick.get("college"))
    print(f"Rookie class {year}: {sum(player['isRookie'] for player in players)} players")
    return year


def fantasypros_overall(offseason, season, mapped, crosswalk):
    types = ("draft", "all") if offseason else ("draft",)
    pages = ("/nfl/rankings/ppr-cheatsheets.php", "/nfl/rankings/consensus-cheatsheets.php") if offseason else (
        "/nfl/rankings/ros-ppr-overall.php",
    )
    for kind in types:
        try:
            frame = nfl.load_ff_rankings(type=kind)
            for page in pages:
                entries = frame.filter(frame["fp_page"] == page)
                if kind == "all" and "scrape_date" in entries.columns and entries.height:
                    entries = entries.filter(entries["scrape_date"].cast(str).str.slice(0, 4) == str(season))
                    entries = entries.sort("scrape_date", descending=True)
                result = mapped(entries.to_dicts(), "id", "ecr", crosswalk)
                if result:
                    return result
        except Exception as error:
            print(f"FantasyPros {kind}: {error}")
    if offseason:
        try:
            response = get("https://www.fantasypros.com/nfl/rankings/ppr-cheatsheets.php")
            marker = re.search(r"\bvar\s+ecrData\s*=\s*", response.text)
            if marker:
                payload, _ = json.JSONDecoder().raw_decode(response.text[marker.end():])
                if payload.get("ranking_type_name") == "draft" and int(payload["year"]) <= season:
                    return mapped(payload["players"], "player_id", "rank_ecr", crosswalk)
        except (requests.RequestException, ValueError, TypeError, KeyError) as error:
            print(f"FantasyPros published draft board: {error}")
    return {}


def roster_lookup(season):
    try:
        entries = nfl.load_rosters(seasons=[season]).to_dicts()
    except Exception as error:
        print(f"Roster lookup unavailable for {season}: {error}")
        return {}
    lookup = {}
    for entry in entries:
        keys = [("name", normalize(entry.get("full_name")), entry.get("position"))]
        keys += [(field, str(entry[field])) for field in ("gsis_id", "sleeper_id") if entry.get(field)]
        for key in keys:
            lookup.setdefault(key, []).append(entry)
    print(f"Cross-checked {len(entries)} nflverse roster entries for {season}")
    return lookup


def current_roster(lookup, external, profile, name, position):
    candidates = lookup.get(("sleeper_id", external)) or lookup.get(("gsis_id", str(profile.get("gsis_id"))))
    if not candidates:
        candidates = lookup.get(("name", name, position), [])
    team = profile.get("team")
    return max(candidates, key=lambda row: (row.get("week") or 0, row.get("status") == "RET",
        row.get("team") == team, row.get("status") in ROSTERED), default={})


def main():
    path = DATA / "rankings.json"
    base_path = ROOT / "snapshot/players.json"
    if not base_path.exists():
        base_path = ROOT / "public/snapshot/players.json"
    if not base_path.exists() and (ROOT / ".deploy/public-refresh-path.txt").exists():
        from pathlib import Path
        base_path = Path((ROOT / ".deploy/public-refresh-path.txt").read_text().strip()) / "public/snapshot/players.json"
    previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    base_board = json.loads(base_path.read_text(encoding="utf-8")) if base_path.exists() else previous
    board = previous or base_board
    by_id = {player["id"]: player for player in [*base_board["players"], *board["players"]]}
    now = datetime.now(timezone.utc)
    season, week, schedule_games = season_context(previous, now)
    is_offseason = week > 18
    mode = "offseason" if is_offseason else "in_season"
    draft_season = max(season, now.year) if is_offseason else season
    rosters = roster_lookup(draft_season)
    sleeper = get("https://api.sleeper.app/v1/players/nfl").json()
    injuries = {"questionable":"Q", "doubtful":"D", "out":"O", "ir":"IR", "pup":"PUP", "suspended":"O",
                "q":"Q", "d":"D", "o":"O"}
    players = []
    undrafted_team_ids = set()
    sleeper_ids = {}
    for external, profile in sleeper.items():
        name, position = profile.get("full_name"), profile.get("position")
        status = str(profile.get("status") or "").strip().casefold()
        if not name or profile.get("active") is not True or status in {"retired", "inactive"} or position not in SKILL | {"K"}:
            continue
        id = normalize(name)
        if not id or id in sleeper_ids.values():
            continue
        roster = current_roster(rosters, external, profile, id, position)
        roster_status = roster.get("status")
        if roster_status == "RET":
            continue
        team = str(profile.get("team") or "").strip()
        if team and roster_status in ROSTERED:
            team = roster.get("team") or team
        elif roster_status in RELEASED and roster.get("team") == team:
            team = ""
        sleeper_ids[external] = id
        if profile.get("years_exp") == 0 and team and team != "FA":
            undrafted_team_ids.add(id)
        player = by_id.get(id, {})
        players.append({**player, "id":id, "name":name, "sleeper_id":external,
                        "team":team or "FA", "active":True, "position":position,
                        "depth":profile.get("depth_chart_order"), "depthPosition":profile.get("depth_chart_position"),
                        "injury":injuries.get(str(profile.get("injury_status") or "").casefold(),"ACTIVE"),
                        "experience":profile.get("years_exp") or 0, "age":profile.get("age") or 0,
                        "college":profile.get("college") or player.get("college"),
                        "rank":player.get("rank",9999), "projected":player.get("projected",0),
                        "trending":player.get("trending",0)})
    ids = nfl.load_ff_playerids().to_dicts()
    fp_ids = {str(row.get("fantasypros_id") or row.get("fp_id")):sleeper_ids[str(row["sleeper_id"])]
              for row in ids if str(row.get("sleeper_id")) in sleeper_ids}
    print(f"{mode}: {season} Week {week}")
    rookie_year = rookie_class(players, ids, previous.get("rookieClassYear"), undrafted_team_ids)
    for player in players:
        player.setdefault("isRookie", False)
        if is_offseason:
            for field in ("matchup", "playoffSchedule", "playoffSosAvgRank", "playoffSosTier", "fantasyProsWeeklyEcr"):
                player.pop(field, None)
    def mapped(entries, id_field, value_field, crosswalk, maximum=math.inf):
        result = {}
        for entry in entries:
            id = crosswalk.get(str(entry.get(id_field)))
            value = rank(entry.get(value_field), maximum)
            if id and value is not None:
                result.setdefault(id, value)
        return result
    has_current_ecr = refresh(players, "fantasyProsEcr", lambda: fantasypros_overall(is_offseason, draft_season, mapped, fp_ids))
    has_weekly_ecr = False
    if not is_offseason:
        has_weekly_ecr = refresh(players, "fantasyProsWeeklyEcr", lambda: mapped(
            (r for r in nfl.load_ff_rankings(type="week").to_dicts()
             if r.get("page") in {"qb", "ppr-rb", "ppr-wr", "ppr-te"}),
            "fantasypros_id", "ecr", fp_ids))

    def refresh_calc(endpoint, checked, rank_field, value_field):
        if checked and now - datetime.fromisoformat(checked) < timedelta(hours=3):
            return checked
        try:
            items = get(endpoint).json()
            values = {sleeper_ids[str(item["player"].get("sleeperId"))]: item for item in items
                      if str(item["player"].get("sleeperId")) in sleeper_ids}
            if not values:
                raise ValueError("no player IDs matched")
            for player in players:
                item = values.get(player["id"], {})
                player[rank_field] = rank(item.get("overallRank"))
                player[value_field] = item.get("value")
            print(f"{rank_field}: matched {len(values)} players")
            return now.isoformat()
        except (requests.RequestException, ValueError, TypeError, KeyError) as error:
            print(f"{rank_field}: keeping prior values ({error})")
            return checked

    calc_checked = refresh_calc(CALC, previous.get("fantasyCalcCheckedAt"), "fantasyCalcRank", "fantasyCalcValue")
    espn_ids = {str(row["espn_id"]): sleeper_ids[str(row["sleeper_id"])] for row in ids
                if row.get("espn_id") and str(row.get("sleeper_id")) in sleeper_ids}
    dynasty_trade = dynasty_snapshot(previous.get("dynastyTrade", {}), normalize,
                                     sleeper_ids=sleeper_ids, espn_ids=espn_ids, now=now)
    baseline = dynasty_trade["formats"].get("1:1:none")
    dynasty_checked = baseline["checkedAt"] if baseline else previous.get("fantasyCalcDynastyCheckedAt")
    if baseline:
        dynasty_by_player = {asset["playerId"]: asset_id for asset_id, asset in dynasty_trade["assets"].items()
                             if asset["kind"] == "player" and asset_id in baseline["values"]}
        for player in players:
            asset_id = dynasty_by_player.get(player["id"])
            player["dynastyRank"] = baseline["ranks"].get(asset_id)
            player["dynastyValue"] = baseline["values"].get(asset_id)
    print(f"FantasyCalc dynasty: {len(dynasty_trade['formats'])} formats, {len(dynasty_trade['assets'])} assets")
    refresh(players, "sleeper", lambda: mapped(
        ({"external": k, "value": v.get("search_rank")} for k,v in sleeper.items()),
        "external", "value", sleeper_ids, 500))
    def espn(draft_year):
        base = f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{draft_year}"
        query = {"limit":350, "filterActive":{"value":True}, "sortDraftRanks":{"sortPriority":100,"sortAsc":True,"value":"PPR"}}
        headers = {"User-Agent":"Mozilla/5.0","x-fantasy-filter":json.dumps(query)}
        def extract(payload):
            items = payload if isinstance(payload,list) else payload.get("players",[])
            result = {}
            for item in items:
                player = item.get("player",item)
                value = rank(player.get("draftRanksByRankType",{}).get("PPR",{}).get("rank"))
                if player.get("active") is not False and value is not None and (id:=normalize(player.get("fullName"))):
                    result[id] = value
            return result
        direct = extract(get(base+"/players?view=players_wl",headers=headers).json())
        if direct:
            return direct
        headers["x-fantasy-filter"] = json.dumps({"players":query})
        return extract(get(base+"/segments/0/leaguedefaults/3?view=kona_player_info",headers=headers).json())
    has_current_espn = refresh(players, "espn", lambda: espn(draft_season))
    if not has_current_espn and draft_season != season:
        refresh(players, "espn", lambda: espn(season))
    players = [p for p in players if p["team"] != "FA" or (
        (has_current_ecr and rank(p.get("fantasyProsEcr")) is not None)
        or (has_weekly_ecr and rank(p.get("fantasyProsWeeklyEcr")) is not None)
        or (has_current_espn and rank(p.get("espn")) is not None)
    )]
    for player in players:
        valid = [(value,weight) for field,weight in WEIGHTS.items() if (value:=rank(player.get(field),500 if field=="sleeper" else math.inf)) is not None]
        player["rankSourceCount"] = len(valid)
        if valid:
            player["consensusScore"] = sum(value*weight for value,weight in valid)/sum(weight for _,weight in valid)
            player["rankSpread"] = pstdev(value for value,_ in valid)
        else:
            player.pop("consensusScore",None)
            player.pop("rankSpread",None)
    ranked = sorted((p for p in players if "consensusScore" in p),
                    key=lambda p: (p["consensusScore"], p["rank"], p["id"]))
    for index, player in enumerate(ranked, 1):
        player.update(rank=index, tier=(index-1)//14+1)
    main_board = ranked[:300]
    if is_offseason:
        main_board += sorted((p for p in players if p.get("dynastyRank")), key=lambda p: p["dynastyRank"])[:300]
    selected = {p["id"]: p for p in [*main_board, *(p for p in players if p["isRookie"] or (p["position"]=="K" and p["team"]!="FA"))]}
    players = list(selected.values())
    matchups = None if is_offseason else previous.get("matchups")
    if matchups and (matchups["season"], matchups["week"]) != (season, week):
        matchups = None
    stats_feed = previous.get("statsFeed")
    try:
        if not is_offseason and schedule_games:
            stats = nfl.load_player_stats([season]).to_dicts()
            current = ratings(stats, week)
            opponents = {}
            playoffs = {}
            for game in schedule_games:
                game_week=game.get("week")
                if game.get("game_type")=="REG" and game_week in {week,15,16,17}:
                    home,away=(("LAR" if game[key]=="LA" else game[key]) for key in ("home_team","away_team"))
                    for team, opponent, is_home in ((home,away,True),(away,home,False)):
                        entry={"opponent":opponent,"isHome":is_home}
                        if game_week==week:
                            opponents[team]=entry
                        if game_week in {15,16,17}:
                            playoffs.setdefault(team,[]).append({"week":game_week,**entry})
            if current:
                matchups = {"season":season, "week":week, "defenseVsPosition":current,"opponents":opponents,"playoffs":playoffs}
                for player in players:
                    schedule=[]
                    for game in playoffs.get(player["team"],[]):
                        rating=current.get(game["opponent"],{}).get(player["position"])
                        if rating:
                            schedule.append({**game,**rating})
                    player["playoffSchedule"]=sorted(schedule,key=lambda game:game["week"])
                    if len(schedule)==3:
                        avg=sum(game["dvpRank"] for game in schedule)/3
                        player["playoffSosAvgRank"]=round(avg,2)
                        player["playoffSosTier"]="Easy" if avg>=20 else "Neutral" if avg>=13 else "Tough"
            def optional(loader):
                try:
                    return loader().to_dicts()
                except Exception as error:
                    print(f"Optional trend feed: {error}")
                    return []
            opportunities=optional(lambda:nfl.load_ff_opportunity(seasons=[season],stat_type="weekly"))
            snaps=optional(lambda:nfl.load_snap_counts(seasons=[season]))
            trends=player_trends(stats,opportunities,snaps,week+1,ids,sleeper_ids)
            coverage = sorted({(int(row["week"]), row.get("team") or row.get("recent_team") or "")
                               for row in stats if row.get("season_type")=="REG" and row["week"]<=week})
            snap_coverage = sorted({(int(row["week"]), row.get("team") or "")
                                    for row in snaps if row.get("game_type")=="REG" and row["week"]<=week})
            target_coverage = sorted({(int(row["week"]), row.get("team") or row.get("recent_team") or "")
                                      for row in stats if row.get("season_type")=="REG" and row["week"]<=week
                                      and row.get("target_share") is not None})
            feed = {"season":season, "boxScores":[list(row) for row in coverage],
                    "snaps":[list(row) for row in snap_coverage], "targets":[list(row) for row in target_coverage]}
            prior = stats_feed or {}
            changed = any(prior.get(key)!=value for key,value in feed.items())
            completed = {(g["week"], "LAR" if g[field]=="LA" else g[field])
                         for g in schedule_games if g["game_type"]=="REG" and g["week"]==week
                         and g.get("result") is not None for field in ("home_team","away_team")}
            pending = bool(completed - (set(coverage) & set(snap_coverage) & set(target_coverage)))
            stats_feed = {**feed, "stats_last_synced_at":datetime.now(timezone.utc).isoformat() if changed else prior.get("stats_last_synced_at"),
                          "status":"updated" if changed and not pending else "waiting"}
            for player in players:
                if player["id"] in trends:
                    player.update(trends[player["id"]])
            for position in SKILL:
                leaders=sorted((p for p in players if p["position"]==position and p["id"] in trends),
                               key=lambda p:-p["current"]["points"])
                for index, player in enumerate(leaders,1):
                    player["current"]["finish"]=index
            print(f"Matchup ratings: {len(current)} defenses for {season} Week {week}")
    except (requests.RequestException, ValueError, KeyError, TypeError, OSError) as error:
        print(f"Matchup refresh: keeping prior ratings ({error})")
    if matchups and matchups.get("opponents"):
        for player in players:
            opponent = matchups["opponents"].get(player["team"])
            metric = matchups["defenseVsPosition"].get(opponent["opponent"], {}).get(player["position"]) if opponent else None
            player["matchup"] = {**opponent, **metric} if metric else None
    previous_weather = {(game["game_id"], game.get("kickoff_at")): game
                        for game in previous.get("games", [])}
    games, team_schedule = schedule_weather(schedule_games, week, now, previous_weather)
    pace_status = refresh_pace(games, season, {game["game_id"]: game for game in previous_weather.values()}
                               if previous.get("season") == season else {})
    print(f"Game pace: {pace_status}")
    for player in players:
        default_status = "FA" if player["team"] == "FA" else "OFFSEASON" if is_offseason else "TBD"
        player["schedule"] = team_schedule.get(player["team"], {
            "status": default_status, "game_id": None, "opponent": None, "kickoff_time": None,
        })
    write_if_changed(path, {
        "season": season, "week": week, "mode": mode, "rookieClassYear": rookie_year, "activePlayersOnly": True,
        "players": players, "sources": board.get("sources", []), "fantasyCalcCheckedAt": calc_checked,
        "fantasyCalcDynastyCheckedAt": dynasty_checked, "dynastyTrade": dynasty_trade, "matchups": matchups,
        "games": games, "teamSchedule": team_schedule, "statsFeed": stats_feed, "last_synced": datetime.now(timezone.utc).isoformat(),
    })


if __name__ == "__main__":
    main()
