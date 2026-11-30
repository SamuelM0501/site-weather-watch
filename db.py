"""SQLite storage: one database that integrates every data source."""
import os
import sqlite3
import threading
from contextlib import contextmanager

import pandas as pd

from config import DB_PATH, STATIONS

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS stations (
    station_id TEXT PRIMARY KEY,
    name       TEXT,
    lat        REAL,
    lon        REAL
);

-- Observed (actual) weather, one row per station per hour.
-- source = 'iem_archive' (Iowa Environmental Mesonet) or 'aviationweather' (NOAA live METAR)
CREATE TABLE IF NOT EXISTS observations (
    station_id  TEXT REFERENCES stations(station_id),
    obs_time    TEXT,          -- UTC hour, 'YYYY-MM-DDTHH:00'
    temp_c      REAL,
    wind_kmh    REAL,
    precip      INTEGER,       -- 1 if precipitation was reported that hour
    wx          TEXT,          -- raw present-weather codes, e.g. '-RA BR'
    source      TEXT,
    fetched_at  TEXT,
    PRIMARY KEY (station_id, obs_time)
);

-- Raw numerical-model forecasts from Open-Meteo.
-- issued_at = UTC hour the snapshot was downloaded, or 'archive' for the
-- Historical Forecast API used to replay the past.
CREATE TABLE IF NOT EXISTS forecasts (
    station_id  TEXT REFERENCES stations(station_id),
    issued_at   TEXT,
    valid_time  TEXT,
    temp_c      REAL,
    pop         REAL,          -- precipitation probability, %
    precip_mm   REAL,
    wind_kmh    REAL,
    source      TEXT,
    PRIMARY KEY (station_id, issued_at, valid_time)
);

-- Every prediction the model makes, later joined with the actual value.
CREATE TABLE IF NOT EXISTS predictions (
    station_id   TEXT,
    variable     TEXT,         -- temp | wind | rain
    issued_at    TEXT,
    target_time  TEXT,
    lead_h       INTEGER,
    raw          REAL,         -- Open-Meteo value (rain: probability 0-1)
    corrected    REAL,         -- our self-correcting model
    features     TEXT,         -- JSON feature vector used at prediction time
    mode         TEXT,         -- replay | live
    actual       REAL,         -- filled in when the observation arrives
    evaluated_at TEXT,
    PRIMARY KEY (station_id, variable, issued_at, target_time)
);

-- Model parameters after every learning step (shows how the model updates itself).
CREATE TABLE IF NOT EXISTS model_log (
    station_id TEXT,
    variable   TEXT,
    hour       TEXT,
    n_updates  INTEGER,
    params     TEXT,
    PRIMARY KEY (station_id, variable, hour)
);

-- Per-station engine progress + serialized model state.
CREATE TABLE IF NOT EXISTS engine_state (
    station_id TEXT PRIMARY KEY,
    last_hour  TEXT,
    models     TEXT
);

CREATE TABLE IF NOT EXISTS fetch_log (
    fetched_at TEXT,
    source     TEXT,
    rows       INTEGER,
    status     TEXT
);

CREATE INDEX IF NOT EXISTS idx_pred_target ON predictions(station_id, target_time);
CREATE INDEX IF NOT EXISTS idx_fc_valid ON forecasts(station_id, valid_time);
"""


@contextmanager
def connect():
    with _lock:
        os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=30)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)
        conn.executemany(
            "INSERT OR REPLACE INTO stations VALUES (?,?,?,?)",
            [(k, v["name"], v["lat"], v["lon"]) for k, v in STATIONS.items()],
        )


def upsert(table, rows, columns):
    if not rows:
        return 0
    sql = f"INSERT OR REPLACE INTO {table} ({','.join(columns)}) VALUES ({','.join('?' * len(columns))})"
    with connect() as conn:
        conn.executemany(sql, rows)
    return len(rows)


def query(sql, params=()):
    with connect() as conn:
        return pd.read_sql_query(sql, conn, params=params)


def log_fetch(fetched_at, source, rows, status="ok"):
    upsert("fetch_log", [(fetched_at, source, rows, status)], ["fetched_at", "source", "rows", "status"])
