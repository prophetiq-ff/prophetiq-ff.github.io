"""Calculate offensive tempo from nflverse play-by-play without AI or paid feeds."""
from collections import defaultdict
from math import isfinite
from statistics import mean

ALIASES = {"LA": "LAR", "JAC": "JAX", "WSH": "WAS"}
FIELDS = (
    "game_id", "week", "play_id", "posteam", "qtr", "drive", "game_seconds_remaining",
    "half_seconds_remaining", "score_differential", "play_type", "qb_dropback", "two_point_attempt",
)
PACE_FIELDS = ("away_pace", "home_pace", "game_pace_label", "game_pace_sec_per_play",
               "league_pace_sec_per_play")


def valid(value):
    return isinstance(value, (int, float)) and isfinite(value)


def neutral(play):
    return (play["qtr"] in (1, 2, 3) and valid(play["half_seconds_remaining"])
            and play["half_seconds_remaining"] > 120 and valid(play["score_differential"])
            and abs(play["score_differential"]) <= 7)


def average(values):
    return round(mean(values), 2) if values else None


def team_pace(plays):
    games = defaultdict(dict)
    for play in plays:
        team = play["posteam"]
        if not team or play["play_type"] not in ("run", "pass") or play["two_point_attempt"] == 1:
            continue
        games[ALIASES.get(team, team)].setdefault((play["week"], play["game_id"]), []).append(play)

    results = {}
    for team, team_games in games.items():
        ordered = sorted(team_games.items())
        overall, neutral_intervals = [], []
        neutral_plays = neutral_passes = 0
        for _, game in ordered:
            previous = None
            for play in game:
                is_neutral = neutral(play)
                if is_neutral:
                    neutral_plays += 1
                    neutral_passes += play["play_type"] == "pass" or play["qb_dropback"] == 1
                clock = play["game_seconds_remaining"]
                if (previous and valid(clock) and valid(previous["game_seconds_remaining"])
                        and play["qtr"] in (1, 2, 3, 4) and play["qtr"] == previous["qtr"] and play["drive"] is not None
                        and play["drive"] == previous["drive"]):
                    elapsed = previous["game_seconds_remaining"] - clock
                    if 0 <= elapsed <= 60:
                        overall.append(elapsed)
                        if is_neutral and neutral(previous):
                            neutral_intervals.append(elapsed)
                previous = play
        results[team] = {
            "games": len(ordered),
            "plays_per_game": average([len(game) for _, game in ordered]),
            "last3_plays_per_game": average([len(game) for _, game in ordered[-3:]]),
            "seconds_per_play": average(overall),
            "neutral_seconds_per_play": average(neutral_intervals),
            "neutral_pass_rate": round(100 * neutral_passes / neutral_plays, 2) if neutral_plays else None,
        }
    return results


def load_team_pace(season, completed):
    if not completed:
        return {}
    import nflreadpy as nfl
    import polars as pl

    plays = (nfl.load_pbp(seasons=[season])
             .filter(pl.col("game_id").is_in(sorted(completed)) & (pl.col("season_type") == "REG"))
             .select(FIELDS).sort("game_id", "play_id"))
    return team_pace(plays.iter_rows(named=True))


def refresh_pace(games, season, previous, *, offline=False):
    """Attach current season team profiles, retaining a same-game snapshot on feed failure."""
    completed = {game["game_id"] for game in games
                 if game.get("homeScore") is not None and game.get("awayScore") is not None}
    profiles = {}
    status = "unavailable"
    if completed and not offline:
        try:
            profiles = load_team_pace(season, completed)
        except Exception as error:
            print(f"Game pace feed unavailable ({type(error).__name__})")
    neutral_values = [pace["neutral_seconds_per_play"] for pace in profiles.values()
                      if pace["neutral_seconds_per_play"] is not None]
    league = average(neutral_values)
    for game in games:
        old = previous.get(game["game_id"], {})
        away, home = (profiles.get(game[side]) for side in ("away", "home"))
        if not (away and home):
            if completed or offline:
                game.update({key: old[key] for key in PACE_FIELDS if key in old})
                if status != "live" and (game.get("away_pace") or game.get("home_pace")):
                    status = "cached"
            continue
        tempo = [away["neutral_seconds_per_play"], home["neutral_seconds_per_play"]]
        combined = average(tempo) if all(value is not None for value in tempo) else None
        label = None
        if league is not None and combined is not None:
            delta = combined - league
            label = "Fast" if delta <= -1.0 else "Slow" if delta >= 1.0 else "Average"
        game.update(away_pace=away, home_pace=home, game_pace_label=label,
                    game_pace_sec_per_play=combined, league_pace_sec_per_play=league)
        status = "live"
    return status
