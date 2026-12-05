"""Collect data, store it, and run the predict -> observe -> learn loop.

Run directly to build the database once:   python pipeline.py --backfill
Run continuously without the dashboard:    python pipeline.py --loop
"""
import argparse
import json
import os
import time
import traceback
from collections import defaultdict

import pandas as pd

import db
import sources
from config import BACKFILL_DAYS, COLLECT_EVERY_SEC, LEADS, LOCAL_TZ, STATIONS
from model import dump_models, load_models

OBS_COLS = ["station_id", "obs_time", "temp_c", "wind_kmh", "precip", "wx", "source", "fetched_at"]
FC_COLS = ["station_id", "issued_at", "valid_time", "temp_c", "pop", "precip_mm", "wind_kmh", "source"]
PRED_COLS = ["station_id", "variable", "issued_at", "target_time", "lead_h", "raw", "corrected",
             "features", "mode", "actual", "evaluated_at"]


def _store_obs(rows, source):
    now = sources.utc_now().isoformat(timespec="seconds")
    return db.upsert("observations", [(r["station_id"], r["obs_time"], r["temp_c"], r["wind_kmh"], r["precip"],
                                       r["wx"], source, now) for r in rows], OBS_COLS)


def _hour_add(h, n):
    return (pd.Timestamp(h) + pd.Timedelta(hours=n)).strftime("%Y-%m-%dT%H:00")


def _local_hour(h):
    return pd.Timestamp(h, tz="UTC").tz_convert(LOCAL_TZ).hour


# ---------------------------------------------------------------- engine
def run_engine():
    """Walk forward hour by hour through new observations for every station.

    At each observed hour H:
      1. score every earlier prediction that targeted H and update the model
      2. issue fresh predictions for H+1 ... H+12 using the latest forecast
         that was available at H (live snapshot, or the archive when replaying)
    """
    obs = db.query("SELECT station_id, obs_time, temp_c, wind_kmh, precip FROM observations")
    fc = db.query("SELECT station_id, issued_at, valid_time, temp_c, pop, wind_kmh FROM forecasts")
    obs_d = {(r.station_id, r.obs_time): r for r in obs.itertuples()}

    archive, snaps = {}, defaultdict(list)
    for r in fc.itertuples():
        if r.issued_at == "archive":
            archive[(r.station_id, r.valid_time)] = r
        else:
            snaps[(r.station_id, r.valid_time)].append(r)
    for v in snaps.values():
        v.sort(key=lambda r: r.issued_at)

    def forecast_at(st, issued, valid):
        best = None
        for r in snaps.get((st, valid), []):
            if r.issued_at <= issued:
                best = r
        if best is not None:
            return best, "live"
        a = archive.get((st, valid))
        return (a, "replay") if a is not None else (None, None)

    state = db.query("SELECT * FROM engine_state")
    state = {r.station_id: r for r in state.itertuples()}
    total_new = 0

    for st in STATIONS:
        s = state.get(st)
        last_hour = s.last_hour if s is not None else ""
        models = load_models(s.models if s is not None else None)

        pend_df = db.query("SELECT * FROM predictions WHERE station_id=? AND actual IS NULL", (st,))
        pending = defaultdict(list)
        for r in pend_df.to_dict("records"):
            pending[r["target_time"]].append(r)

        hours = sorted(h for (s_, h) in obs_d if s_ == st and h > last_hour)
        if not hours:
            continue
        out_rows, log_rows = [], []

        for H in hours:
            o = obs_d[(st, H)]
            actual = {"temp": o.temp_c, "wind": o.wind_kmh, "rain": o.precip}

            # 1) learn from predictions that targeted this hour
            learned = False
            for p in pending.pop(H, []):
                y = actual[p["variable"]]
                if y is None or pd.isna(y):
                    continue
                x = json.loads(p["features"])
                m = models[p["variable"]]
                if p["variable"] == "rain":
                    m.update(x, float(y))
                else:
                    m.update(x, float(y) - p["raw"])
                p["actual"], p["evaluated_at"] = float(y), H
                out_rows.append(p)
                learned = True
            if learned:
                for var, m in models.items():
                    log_rows.append((st, var, H, m.n, json.dumps(m.params())))

            # 2) issue new predictions from this hour
            now_fc, _ = forecast_at(st, H, H)
            err_t = (o.temp_c - now_fc.temp_c) if now_fc is not None and pd.notna(o.temp_c) else 0.0
            err_w = (o.wind_kmh - now_fc.wind_kmh) if now_fc is not None and pd.notna(o.wind_kmh) else 0.0
            lh = None
            for L in LEADS:
                T = _hour_add(H, L)
                f, mode = forecast_at(st, H, T)
                if f is None or pd.isna(f.temp_c):
                    continue
                lh = _local_hour(T)
                xt = models["temp"].features(f.temp_c, lh, L, err_t, 10.0)
                xw = models["wind"].features(f.wind_kmh, lh, L, err_w, 20.0)
                p_raw = (f.pop if pd.notna(f.pop) else 0.0) / 100
                xr = models["rain"].features(p_raw, o.precip, L)
                new = [
                    ("temp", f.temp_c, f.temp_c + models["temp"].predict_error(xt), xt),
                    ("wind", f.wind_kmh, max(0.0, f.wind_kmh + models["wind"].predict_error(xw)), xw),
                    ("rain", p_raw, models["rain"].predict(xr), xr),
                ]
                for var, raw, corr, x in new:
                    row = {"station_id": st, "variable": var, "issued_at": H, "target_time": T, "lead_h": L,
                           "raw": float(raw), "corrected": round(float(corr), 4), "features": json.dumps(x),
                           "mode": mode, "actual": None, "evaluated_at": None}
                    pending[T].append(row)
                    out_rows.append(row)
                    total_new += 1

        db.upsert("predictions", [tuple(r[c] for c in PRED_COLS) for r in out_rows], PRED_COLS)
        db.upsert("model_log", log_rows, ["station_id", "variable", "hour", "n_updates", "params"])
        db.upsert("engine_state", [(st, hours[-1], dump_models(models))], ["station_id", "last_hour", "models"])
    return total_new


# ---------------------------------------------------------------- collectors
SEED_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seed")


def _seed_rows(name):
    """Rows from the saved copy of the archives in seed/ (used only if an archive API is unavailable)."""
    df = pd.read_csv(os.path.join(SEED_DIR, name), keep_default_na=False, na_values=[""])
    return [{k: (None if pd.isna(v) else v) for k, v in r.items()} for r in df.to_dict("records")]


def save_seed(days=BACKFILL_DAYS):
    """Download both archives and save them to seed/ (run: python pipeline.py --save-seed)."""
    os.makedirs(SEED_DIR, exist_ok=True)
    pd.DataFrame(sources.fetch_metar_archive(days)).to_csv(os.path.join(SEED_DIR, "observations.csv"), index=False)
    pd.DataFrame(sources.fetch_forecast_archive(days), columns=FC_COLS).to_csv(
        os.path.join(SEED_DIR, "forecasts.csv"), index=False)


def backfill(days=BACKFILL_DAYS):
    """Fill the database from the archives. If an archive API refuses (e.g. HTTP 429 rate limit on a
    shared cloud IP), fall back to the saved copy in seed/ so the dashboard can still start."""
    now = sources.utc_now().isoformat(timespec="seconds")
    try:
        n = _store_obs(sources.fetch_metar_archive(days), "iem_archive")
        db.log_fetch(now, "IEM METAR archive", n)
    except Exception as e:
        print("IEM archive unavailable, using saved copy:", e, flush=True)
        n = _store_obs(_seed_rows("observations.csv"), "iem_archive_saved_copy")
        db.log_fetch(now, "IEM METAR archive", n, f"saved copy used ({type(e).__name__})")
    try:
        n = db.upsert("forecasts", sources.fetch_forecast_archive(days), FC_COLS)
        db.log_fetch(now, "Open-Meteo historical forecast", n)
    except Exception as e:
        print("Open-Meteo archive unavailable, using saved copy:", e, flush=True)
        rows = [tuple(r[c] for c in FC_COLS[:-1]) + ("open-meteo_historical_forecast_saved_copy",)
                for r in _seed_rows("forecasts.csv")]
        n = db.upsert("forecasts", rows, FC_COLS)
        db.log_fetch(now, "Open-Meteo historical forecast", n, f"saved copy used ({type(e).__name__})")
    # Only replay the requested window (ending at the newest observation), starting from a fresh model.
    last = db.query("SELECT MAX(obs_time) AS m FROM observations")["m"][0]
    cutoff = (pd.Timestamp(last) - pd.Timedelta(days=days)).strftime("%Y-%m-%dT%H:00")
    with db.connect() as conn:
        conn.execute("DELETE FROM observations WHERE obs_time < ?", (cutoff,))
    return run_engine()


def live_update():
    now = sources.utc_now().isoformat(timespec="seconds")
    status = []
    for name, fn in [("Open-Meteo forecast", lambda: db.upsert("forecasts", sources.fetch_forecast_live(), FC_COLS)),
                     ("NOAA aviationweather METAR", lambda: _store_obs(sources.fetch_metar_live(), "aviationweather"))]:
        try:
            n = fn()
            db.log_fetch(now, name, n)
            status.append(f"{name}: {n} rows")
        except Exception as e:  # keep running if one source is down
            db.log_fetch(now, name, 0, f"error: {e}")
            status.append(f"{name}: ERROR {e}")
    new = run_engine()
    return "; ".join(status) + f"; {new} new predictions"


def ensure_database():
    db.init_db()
    n = db.query("SELECT COUNT(*) AS n FROM observations")["n"][0]
    if n == 0:
        print("Empty database -> backfilling", BACKFILL_DAYS, "days ...", flush=True)
        print("Backfill created", backfill(), "predictions", flush=True)


def collector_loop():
    while True:
        try:
            print(time.strftime("%H:%M:%S"), live_update(), flush=True)
        except Exception:
            traceback.print_exc()
        time.sleep(COLLECT_EVERY_SEC)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true", help="build the database from archives (if empty)")
    ap.add_argument("--loop", action="store_true", help="keep collecting live data")
    ap.add_argument("--save-seed", action="store_true", help="refresh the saved archive copy in seed/")
    a = ap.parse_args()
    if a.save_seed:
        save_seed()
        print("Saved archive copy to", SEED_DIR)
        raise SystemExit
    ensure_database()
    if a.loop:
        collector_loop()
    else:
        print(live_update())
