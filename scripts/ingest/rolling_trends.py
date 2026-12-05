"""Compute recent usage against season averages, preserving missing measurements."""
from math import isfinite
from statistics import mean


def average(games, field):
    values = [game[field] for game in games if isinstance(game.get(field), (int, float)) and isfinite(game[field])]
    return mean(values) if values else None


def rolling_metrics(games, through_week=None):
    weeks = sorted({game["week"] for game in games})
    if not weeks:
        return {}
    recent = [game for game in games if game["week"] >= (through_week or weeks[-1]) - 2]
    def delta(field):
        baseline, current = average(games, field), average(recent, field)
        return round(current - baseline, 4) if baseline is not None and current is not None else None
    last3 = average(recent, "actualPts")
    return {"last3Ppg": round(last3, 3) if last3 is not None else None,
            "ppgDelta": delta("actualPts"), "targetShareDelta": delta("targetShare"),
            "carriesDelta": delta("carries"), "snapShareDelta": delta("snapPct")}
