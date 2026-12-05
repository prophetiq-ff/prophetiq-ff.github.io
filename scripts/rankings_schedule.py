"""Build a single schedule and kickoff-weather snapshot for the rankings sync."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from math import isfinite
from zoneinfo import ZoneInfo

import requests

from ingest.stadium_weather import STADIUMS, closest_forecast, normalize_weather, stadium_for

FIELDS = ("temperature_2m", "wind_speed_10m", "wind_gusts_10m", "weather_code")
SNOW = {71, 73, 75, 77, 85, 86}
RAIN = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}


def kickoff_time(game):
    if not game.get("gameday") or not game.get("gametime"):
        return None
    return datetime.fromisoformat(f"{game['gameday']}T{game['gametime']}").replace(
        tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)


def hourly_at_venue(coords):
    try:
        response = requests.get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": coords[0], "longitude": coords[1], "hourly": ",".join(FIELDS),
            "timezone": "GMT", "timeformat": "unixtime", "temperature_unit": "fahrenheit",
            "wind_speed_unit": "mph", "forecast_days": 8, "past_days": 1,
        }, timeout=12)
        response.raise_for_status()
        data = response.json()["hourly"]
        return list(zip(data["time"], *(data[field] for field in FIELDS)))
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        print(f"Forecast unavailable for {coords}: {error}")
        return []


def weather_at(slots, start):
    try:
        stamp, temp, wind, gust, code = closest_forecast(slots, start.timestamp(), lambda row: row[0])
    except ValueError:
        return normalize_weather(tbd=True)
    if abs(stamp - start.timestamp()) > 3600 or code is None:
        return normalize_weather(tbd=True)
    label = "Clear" if code <= 1 else "Snow" if code in SNOW else "Rain" if code in RAIN else "Overcast"
    return normalize_weather(temp=temp, wind=wind, gust=gust, label=label, provider="Open-Meteo",
                             forecast_at=datetime.fromtimestamp(stamp, timezone.utc).isoformat())


def schedule_weather(schedule, week, now, previous):
    """Return one shared matchup per game and one explicit assignment per team."""
    aliases = {"LA": "LAR", "JAC": "JAX", "WSH": "WAS"}
    regular = [g for g in schedule if g["game_type"] == "REG"]
    current = [g for g in regular if g["week"] == week]
    if week <= 18 and not current:
        raise ValueError(f"No regular-season games found for Week {week}")
    games = {}
    locations = set()
    for raw in regular:
        if raw["week"] not in {week, week + 1} and raw.get("result") is None:
            continue
        home, away = (aliases.get(raw[field], raw[field]) for field in ("home_team", "away_team"))
        venue = stadium_for({**raw, "home_team": home})
        start = kickoff_time(raw)
        roof = raw.get("roof")
        dome = roof in {"dome", "closed"} or bool(venue and venue.is_dome and roof != "open")
        coords = (venue.lat, venue.lon) if venue else None
        kickoff = start.isoformat() if start else None
        key = (raw["game_id"], kickoff)
        games[key] = (raw, home, away, start, dome, coords)
        if not dome and coords and start and now - timedelta(days=1) <= start <= now + timedelta(days=7):
            if start >= now or key not in previous or previous[key]["weather"]["weather_status"] != "FORECAST":
                locations.add(coords)

    coords_sorted = sorted(locations)
    with ThreadPoolExecutor(max_workers=8) as executor:
        slots = dict(zip(coords_sorted, executor.map(hourly_at_venue, coords_sorted)))

    records = []
    team_schedule = {}
    for (game_id, kickoff), (raw, home, away, start, dome, coords) in games.items():
        prior = previous.get((game_id, kickoff), {}).get("weather")
        if dome:
            weather = normalize_weather(dome=True)
        elif start and start < now and prior and prior["weather_status"] == "FORECAST":
            weather = prior
        else:
            weather = weather_at(slots.get(coords, []), start) if start else normalize_weather(tbd=True)
        total, spread = raw.get("total_line"), raw.get("spread_line")
        total = total if isinstance(total, (int, float)) and isfinite(total) else None
        spread = -spread if isinstance(spread, (int, float)) and isfinite(spread) else None
        home_total = (total-spread)/2 if total is not None and spread is not None else None
        records.append({
            "game_id": game_id, "kickoff_at": kickoff, "home": home, "away": away,
            "homeScore": raw.get("home_score") if raw.get("result") is not None else None,
            "awayScore": raw.get("away_score") if raw.get("result") is not None else None,
            "week": raw["week"], "date": str(raw["gameday"]), "stadium": raw.get("stadium"),
            "total": total, "spread": spread, "homeTotal": home_total,
            "awayTotal": total-home_total if total is not None and home_total is not None else None,
            "fallback": False, "source": "nflverse", "weather": weather, "props": {},
        })
        if raw["week"] == week:
            for team, opponent in ((home, away), (away, home)):
                team_schedule[team] = {"status": "SCHEDULED", "game_id": game_id,
                                       "opponent": opponent, "kickoff_time": kickoff}
    if current:
        for team in STADIUMS.keys() - team_schedule.keys():
            team_schedule[team] = {"status": "BYE", "game_id": None, "opponent": "BYE", "kickoff_time": None}
    print(f"Schedule and weather: {len(records)} games, {len(locations)} stadium requests, "
          f"{sum(g['weather']['weather_status'] == 'FORECAST' for g in records)} forecasts")
    return records, team_schedule
