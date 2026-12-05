"""Stadium metadata and compact, provider-independent kickoff forecasts."""
from dataclasses import dataclass
from math import floor,isfinite

@dataclass(frozen=True)
class Stadium:
    stadium_name:str
    lat:float
    lon:float
    is_dome:bool=False

SOFI=Stadium("SoFi Stadium",33.9535,-118.3392,True)
METLIFE=Stadium("MetLife Stadium",40.8135,-74.0745)
STADIUMS={
    "ARI":Stadium("State Farm Stadium",33.5276,-112.2626,True),
    "ATL":Stadium("Mercedes-Benz Stadium",33.7554,-84.4008,True),
    "BAL":Stadium("M&T Bank Stadium",39.2780,-76.6227),
    "BUF":Stadium("Highmark Stadium",42.77306,-78.79222),
    "CAR":Stadium("Bank of America Stadium",35.2258,-80.8528),
    "CHI":Stadium("Soldier Field",41.8623,-87.6167),
    "CIN":Stadium("Paycor Stadium",39.0954,-84.5160),
    "CLE":Stadium("Huntington Bank Field",41.5061,-81.6995),
    "DAL":Stadium("AT&T Stadium",32.7473,-97.0945,True),
    "DEN":Stadium("Empower Field at Mile High",39.7439,-105.0201),
    "DET":Stadium("Ford Field",42.3400,-83.0456,True),
    "GB":Stadium("Lambeau Field",44.5013,-88.0622),
    "HOU":Stadium("NRG Stadium",29.6847,-95.4107,True),
    "IND":Stadium("Lucas Oil Stadium",39.7601,-86.1639,True),
    "JAX":Stadium("EverBank Stadium",30.3239,-81.6373),
    "KC":Stadium("GEHA Field at Arrowhead Stadium",39.0489,-94.4839),
    "LAC":SOFI,"LAR":SOFI,
    "LV":Stadium("Allegiant Stadium",36.0908,-115.1838,True),
    "MIA":Stadium("Hard Rock Stadium",25.9580,-80.2389),
    "MIN":Stadium("U.S. Bank Stadium",44.9737,-93.2577,True),
    "NE":Stadium("Gillette Stadium",42.0909,-71.2643),
    "NO":Stadium("Caesars Superdome",29.9511,-90.0812,True),
    "NYG":METLIFE,"NYJ":METLIFE,
    "PHI":Stadium("Lincoln Financial Field",39.9008,-75.1675),
    "PIT":Stadium("Acrisure Stadium",40.4468,-80.0158),
    "SEA":Stadium("Lumen Field",47.5952,-122.3316),
    "SF":Stadium("Levi's Stadium",37.4030,-121.9700),
    "TB":Stadium("Raymond James Stadium",27.9759,-82.5033),
    "TEN":Stadium("Nissan Stadium",36.1665,-86.7713),
    "WAS":Stadium("Northwest Stadium",38.9077,-76.8645),
}
NEUTRAL_VENUES={
    name:Stadium(name,lat,lon,dome) for name,lat,lon,dome in [
        ("Melbourne Cricket Ground",-37.820,144.983,False),("Maracanã",-22.912,-43.230,False),
        ("Maracana",-22.912,-43.230,False),("Tottenham Hotspur Stadium",51.604,-0.067,False),
        ("Wembley Stadium",51.556,-0.279,False),("Stade de France",48.924,2.360,False),
        ("Estadio Santiago Bernabéu",40.453,-3.688,True),("Estadio Azteca",19.302,-99.150,False),
        ("Estadio Banorte",19.302,-99.150,False),("Olympiastadion Berlin",52.515,13.240,False),
        ("Allianz Arena",48.219,11.625,False),
    ]
}
VENUES={venue.stadium_name.casefold():venue for venue in (*STADIUMS.values(),*NEUTRAL_VENUES.values())}
VENUES["reliant stadium"]=STADIUMS["HOU"]

def stadium_for(game):
    venue=VENUES.get((game.get("stadium") or "").casefold())
    if venue or game.get("location")=="Neutral":
        return venue
    return STADIUMS.get(game.get("home_team"))

def round_measurement(value):
    return floor(value+.5) if isinstance(value,(int,float)) and isfinite(value) else None

def condition_label(main="",description="",clouds=None):
    text=f"{main} {description}".lower()
    if any(word in text for word in ("thunder","heavy rain","heavy intensity rain")): return "Heavy Rain"
    if any(word in text for word in ("snow","sleet","flurr")): return "Snow"
    if any(word in text for word in ("mist","fog","haze")): return "Fog"
    if "moderate rain" in text or "freezing rain" in text: return "Rain"
    if any(word in text for word in ("rain","drizzle","shower")): return "Light Rain"
    if "overcast" in text or "cloudy" in text and "mostly" in text or (clouds is not None and clouds>=70): return "Overcast"
    if "cloud" in text: return "Partly Cloudy"
    if "clear" in text or "sunny" in text: return "Clear"
    return None

WET={"Light Rain","Rain","Heavy Rain","Snow"}

def closest_forecast(entries,kickoff_unix,timestamp):
    slots=[(timestamp(entry),entry) for entry in entries]
    if not slots or not min(stamp for stamp,_ in slots)<=kickoff_unix<=max(stamp for stamp,_ in slots):
        raise ValueError("Kickoff is outside the returned forecast window")
    return min(slots,key=lambda slot:(abs(slot[0]-kickoff_unix),slot[0]))[1]

def normalize_weather(*,temp=None,wind=None,gust=None,label=None,provider=None,dome=False,bye=False,reason=None,tbd=False,forecast_at=None):
    temp_f=round_measurement(temp)
    wind_mph=round_measurement(wind)
    gust_mph=round_measurement(gust)
    show_gust=gust_mph is not None and (gust>=20 or wind_mph is not None and gust>=wind+8)
    wind_label=None if wind_mph is None else f"{wind_mph} mph"+(f" (G {gust_mph})" if show_gust else "")
    if bye or dome:
        status,venue,tag,summary=("BYE",None,"BYE","BYE — No game this week") if bye else ("DOME","Dome","Dome","Dome — Weather neutral")
        return dict(weather_status=status,venue_type=venue,temp_f=None,wind_mph=None,gust_mph=None,wind_label=None,
            precip_label=None,weather_tag=tag,weather_summary=summary,alert=False)
    if tbd:
        return dict(weather_status="TBD",venue_type="Outdoor",temp_f=None,wind_mph=None,gust_mph=None,
            wind_label=None,precip_label=None,weather_tag=None,weather_summary="Kickoff weather TBD",alert=False)
    if wind is not None and wind>15 or gust is not None and gust>=22:
        tag,impact="Wind Alert","Passing & FG friction"
    elif label in WET:
        tag,impact="Wet / Slick","Ball security & kicking friction"
    elif temp is not None and temp<=32:
        tag,impact="Cold","Cold-weather conditions"
    elif wind is not None and wind>=10:
        tag,impact="Breezy","Moderate wind"
    elif temp is not None and temp>32 and wind is not None and wind<10 and label in {"Clear","Partly Cloudy","Overcast"}:
        tag,impact="Ideal","Ideal conditions"
    else:
        tag,impact=None,reason
    details=["Outdoor",f"{temp_f}°F" if temp_f is not None else None,wind_label,label]
    summary=" · ".join(filter(None,details))+(f" — {impact}" if impact else "")
    concise_label="Rain" if label in {"Light Rain","Heavy Rain"} else label
    kickoff_label=" · ".join(filter(None,(concise_label,f"{temp_f}°F" if temp_f is not None else None,wind_label)))
    return dict(kickoff_label=kickoff_label,forecast_at=forecast_at,weather_status="FORECAST" if provider else "UNAVAILABLE",venue_type="Outdoor",temp_f=temp_f,
        wind_mph=wind_mph,gust_mph=gust_mph,wind_label=wind_label,precip_label=label,weather_tag=tag,
        weather_summary=summary,alert=tag in {"Wind Alert","Wet / Slick"},provider=provider)

def normalize_openweather(entry,forecast_at=None):
    condition=(entry.get("weather") or [{}])[0]
    wind=entry.get("wind") or {}
    result=normalize_weather(temp=(entry.get("main") or {}).get("temp"),wind=wind.get("speed"),gust=wind.get("gust"),
        label=condition_label(condition.get("main",""),condition.get("description",""),(entry.get("clouds") or {}).get("all")),
        provider="OpenWeatherMap",forecast_at=forecast_at)
    return {**result,"owm_condition_id":condition.get("id"),"owm_main":condition.get("main"),"owm_description":condition.get("description")}
