"""Data collectors for the three external sources.

1. Open-Meteo Forecast API            - live numerical weather forecasts (no key)
2. Open-Meteo Historical Forecast API - archived forecasts, used to replay the past
3. NOAA aviationweather.gov METAR API - live observed weather at airports (no key)
4. Iowa Environmental Mesonet (IEM)   - archive of the same METAR observations (no key)
"""
import io
import re
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

from config import STATIONS

HEADERS = {"User-Agent": "cpsc4820-weather-dashboard/1.0 (student project)"}
TIMEOUT = 60

PRECIP_RE = re.compile(r"(DZ|RA|SN|SG|PL|GR|GS|UP|SH|TS)")


def utc_now():
    return datetime.now(timezone.utc)


def hour_str(ts):
    return pd.Timestamp(ts).strftime("%Y-%m-%dT%H:00")


def has_precip(wx):
    """True if a METAR present-weather string reports precipitation at the station."""
    if not isinstance(wx, str) or wx in ("", "M"):
        return False
    tokens = [t for t in wx.split() if not t.startswith("VC")]  # VC = in the vicinity, not on site
    return any(PRECIP_RE.search(t) for t in tokens)


def _to_hourly(df):
    """Collapse raw reports (routine + specials) to one row per station-hour.

    temp/wind come from the report closest to the top of the hour;
    precip = 1 if any report in the preceding hour mentioned precipitation
    (this matches how a 'chance of precipitation' forecast is defined).
    """
    if df.empty:
        return []
    df = df.dropna(subset=["time"]).copy()
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df["precip_flag"] = df["wx"].apply(has_precip).astype(int)
    rows = []
    for st, g in df.groupby("station"):
        g = g.sort_values("time")
        start = g["time"].min().ceil("h")
        end = g["time"].max().floor("h")
        for h in pd.date_range(start, end, freq="h"):
            near = g[(g["time"] - h).abs() <= pd.Timedelta(minutes=20)].copy()
            near = near.dropna(subset=["temp_c"])
            if near.empty:
                continue
            best = near.loc[(near["time"] - h).abs().idxmin()]
            window = g[(g["time"] > h - pd.Timedelta(minutes=60)) & (g["time"] <= h + pd.Timedelta(minutes=20))]
            rows.append({
                "station_id": st,
                "obs_time": hour_str(h),
                "temp_c": float(best["temp_c"]),
                "wind_kmh": None if pd.isna(best["wind_kmh"]) else round(float(best["wind_kmh"]), 1),
                "precip": int(window["precip_flag"].max()) if not window.empty else 0,
                "wx": " ".join(sorted({w for w in window["wx"].dropna() if w not in ("", "M")})),
            })
    return rows


def fetch_metar_live(hours=6):
    """Latest observations from NOAA's Aviation Weather Center."""
    url = "https://aviationweather.gov/api/data/metar"
    r = requests.get(url, params={"ids": ",".join(STATIONS), "format": "json", "hours": hours},
                     headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json() if r.text.strip() else []
    df = pd.DataFrame([{
        "station": d.get("icaoId"),
        "time": pd.to_datetime(d.get("obsTime"), unit="s", utc=True),
        "temp_c": d.get("temp"),
        "wind_kmh": (d.get("wspd") or 0) * 1.852 if isinstance(d.get("wspd"), (int, float)) else None,
        "wx": d.get("wxString") or "",
    } for d in data])
    return _to_hourly(df)


def fetch_metar_archive(days):
    """Historical observations from the Iowa Environmental Mesonet ASOS/METAR archive."""
    end = utc_now() + timedelta(days=1)
    start = utc_now() - timedelta(days=days + 1)
    params = [("station", s) for s in STATIONS] + [
        ("data", "tmpf"), ("data", "sknt"), ("data", "wxcodes"),
        ("year1", start.year), ("month1", start.month), ("day1", start.day),
        ("year2", end.year), ("month2", end.month), ("day2", end.day),
        ("tz", "Etc/UTC"), ("format", "onlycomma"), ("latlon", "no"), ("missing", "M"),
        ("report_type", "3"), ("report_type", "4"),
    ]
    r = requests.get("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py",
                     params=params, headers=HEADERS, timeout=180)
    r.raise_for_status()
    raw = pd.read_csv(io.StringIO(r.text), na_values=["M"])
    df = pd.DataFrame({
        "station": raw["station"],
        "time": raw["valid"],
        "temp_c": (pd.to_numeric(raw["tmpf"], errors="coerce") - 32) * 5 / 9,
        "wind_kmh": pd.to_numeric(raw["sknt"], errors="coerce") * 1.852,
        "wx": raw["wxcodes"].fillna(""),
    })
    df["temp_c"] = df["temp_c"].round(1)
    return _to_hourly(df)


HOURLY_VARS = "temperature_2m,precipitation_probability,precipitation,wind_speed_10m"


def _openmeteo_rows(js, station_id, issued_at, source):
    h = js["hourly"]
    rows = []
    for i, t in enumerate(h["time"]):
        rows.append((station_id, issued_at, t, h["temperature_2m"][i], h["precipitation_probability"][i],
                     h["precipitation"][i], h["wind_speed_10m"][i], source))
    return rows


def fetch_forecast_live():
    """Current Open-Meteo forecast for every station (one snapshot per collector run)."""
    issued_at = hour_str(utc_now())
    rows = []
    for sid, st in STATIONS.items():
        r = requests.get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": st["lat"], "longitude": st["lon"], "hourly": HOURLY_VARS,
            "timezone": "UTC", "past_hours": 2, "forecast_hours": 26,
        }, headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        rows += _openmeteo_rows(r.json(), sid, issued_at, "open-meteo_forecast")
    return rows


def fetch_forecast_archive(days):
    """Archived Open-Meteo forecasts (what the model predicted at the time) for replay."""
    start = (utc_now() - timedelta(days=days + 1)).date().isoformat()
    end = (utc_now() + timedelta(days=1)).date().isoformat()
    rows = []
    for sid, st in STATIONS.items():
        r = requests.get("https://historical-forecast-api.open-meteo.com/v1/forecast", params={
            "latitude": st["lat"], "longitude": st["lon"], "hourly": HOURLY_VARS,
            "timezone": "UTC", "start_date": start, "end_date": end,
        }, headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        rows += _openmeteo_rows(r.json(), sid, "archive", "open-meteo_historical_forecast")
    return rows
