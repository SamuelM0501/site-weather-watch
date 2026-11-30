"""Project-wide settings for the Lower Mainland Site-Weather dashboard."""
import os

# SQLite database (one file holds every source). Override with WEATHER_DB_PATH.
DB_PATH = os.environ.get("WEATHER_DB_PATH", os.path.join(os.path.dirname(__file__), "data", "weather.db"))

# Airport weather stations that publish hourly METAR observations.
STATIONS = {
    "CYVR": {"name": "Vancouver Intl (Richmond)", "lat": 49.183, "lon": -123.168},
    "CYXX": {"name": "Abbotsford (Fraser Valley)", "lat": 49.027, "lon": -122.377},
    "CYYJ": {"name": "Victoria Intl (Vancouver Island)", "lat": 48.642, "lon": -123.433},
    "CYHE": {"name": "Hope (Fraser Canyon)", "lat": 49.370, "lon": -121.493},
}

LOCAL_TZ = "America/Vancouver"

# How many days of history to replay when the database is empty.
BACKFILL_DAYS = int(os.environ.get("BACKFILL_DAYS", "14"))

# Forecast horizons (hours ahead) that the model predicts and is scored on.
LEADS = list(range(1, 13))

# How often the background collector polls the live APIs (seconds).
COLLECT_EVERY_SEC = int(os.environ.get("COLLECT_EVERY_SEC", "600"))

VARIABLES = {
    "temp": {"label": "Temperature (°C)", "metric": "MAE (°C)"},
    "wind": {"label": "Wind speed (km/h)", "metric": "MAE (km/h)"},
    "rain": {"label": "Chance of precipitation (%)", "metric": "Brier score"},
}

# Go / no-go rules for common construction activities.
# t = temperature °C, p = chance of precipitation %, w = wind km/h
ACTIVITIES = {
    "Concrete pour": {
        "rule": lambda t, p, w: t >= 5 and p < 40,
        "text": "≥ 5 °C and < 40 % chance of rain (cold or wet concrete cures weak)",
    },
    "Crane / lifting": {
        "rule": lambda t, p, w: w <= 40,
        "text": "sustained wind ≤ 40 km/h",
    },
    "Roofing & exterior paint": {
        "rule": lambda t, p, w: t >= 10 and p < 20 and w <= 30,
        "text": "≥ 10 °C, < 20 % chance of rain, wind ≤ 30 km/h",
    },
    "General outdoor work": {
        "rule": lambda t, p, w: t >= -5 and p < 70 and w <= 50,
        "text": "≥ -5 °C, < 70 % chance of rain, wind ≤ 50 km/h",
    },
}
