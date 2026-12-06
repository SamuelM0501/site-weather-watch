---
title: Site-Weather Watch
emoji: 🏗️
colorFrom: blue
colorTo: gray
sdk: gradio
sdk_version: 6.32.0
python_version: "3.12"
app_file: app.py
pinned: false
---

# Site-Weather Watch: a self-correcting weather dashboard for construction sites

CPSC 4820 (Data Visualization) final project, Samuel Molina.

* **Live dashboard:** https://site-weather-watch.onrender.com
* **Video demo (about 5 min):** https://drive.google.com/file/d/12vceMSGb258BinXZIZpgjgC8chs7T5-7/view?usp=sharing

A live Gradio dashboard for **construction superintendents and project managers** in Metro Vancouver,
the Fraser Valley and Victoria. It answers one question: *in the next 12 hours, can we pour concrete, run the crane,
roof or paint, and should crews be called in?*

It combines a numerical weather forecast with real airport observations in one SQLite database. Every hour it
compares its earlier predictions with what actually happened and **updates its model**, so the corrected forecast
gets more accurate than the raw forecast over time.

## Data sources (all free, no API key needed)

| # | Source | What | Table |
|---|--------|------|-------|
| 1 | [Open-Meteo Forecast API](https://open-meteo.com/en/docs) | live hourly forecast: temperature, precipitation probability, wind | `forecasts` |
| 2 | [Open-Meteo Historical Forecast API](https://open-meteo.com/en/docs/historical-forecast-api) | archived forecasts, used to replay the last 14 days | `forecasts` (`issued_at='archive'`) |
| 3 | [NOAA Aviation Weather Center METAR API](https://aviationweather.gov/data/api/) | live observations at CYVR, CYXX, CYYJ, CYHE | `observations` |
| 4 | [Iowa Environmental Mesonet ASOS/METAR archive](https://mesonet.agron.iastate.edu/request/download.phtml) | past observations for the replay | `observations` |

## How it works

```
 Open-Meteo forecast ─┐                    ┌─> predictions (raw + corrected, 1-12 h ahead)
                      ├─> SQLite database ─┤
 METAR observations ──┘                    └─> when the observation arrives: score, then update the model
```

1. **Collect** (`sources.py`): every 10 minutes a background thread downloads the latest forecast and observations.
2. **Store** (`db.py`): everything goes into one SQLite database (`data/weather.db`).
3. **Predict -> observe -> learn** (`pipeline.py`, `model.py`): at every observed hour H the engine
   * scores all earlier predictions that targeted H and updates the model with their errors;
   * issues new predictions for H+1 ... H+12.
   Temperature and wind use **recursive least squares** (with a forgetting factor) to predict the raw forecast's error
   from time of day, the error right now, and the forecast level. Precipitation uses an **online logistic calibration**
   of the forecast probability. Both start as "no correction", so every improvement is learned from incoming data.
4. **Replay**: when the database is empty, the last 14 days are replayed hour by hour from the archives
   with exactly the same online loop (no look-ahead), so the learning curve is visible right away. After that the
   dashboard runs on live data (marked as "live" in the database and shaded green in the charts).
5. **Dashboard** (`app.py`): five tabs with filters for station, date range, forecast horizon and variable; it refreshes every 2 minutes.
   * **Site planner**: next 12 h corrected outlook, go/no-go table per activity, recommended work windows.
   * **Forecast vs actual**: raw vs corrected vs observed.
   * **Self-correction**: rolling 24 h error (falling), error reduction by horizon, model weights over time.
   * **Decision impact**: wrong go/no-go calls made by the raw vs corrected forecast.
   * **Data & pipeline**: database contents and collector log.

## Run it locally

Requires Python 3.10+ (tested with 3.12) and an internet connection.

```bash
git clone <this repo>   # or unzip the submitted code
cd vancouver_weather_dashboard
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:7860. On the first start the app builds the database from the archives (about 15 seconds),
then keeps collecting live data while it runs.

Optional:

* `python pipeline.py --backfill`: build/update the database without the dashboard
* `python pipeline.py --loop`: run only the collector
* Environment variables: `BACKFILL_DAYS` (default 14), `COLLECT_EVERY_SEC` (default 600), `WEATHER_DB_PATH`.

## Public link

* `python app.py --share` creates a Gradio share link (`*.gradio.live`).
* If Windows blocks Gradio's tunnel program, use Cloudflare's free quick tunnel instead
  (install: `winget install Cloudflare.cloudflared`), with the app running in another terminal:
  `cloudflared tunnel --url http://127.0.0.1:7860` gives a public `https://<random>.trycloudflare.com` link.

Both links work only while the computer running the app is on.

## Deploy to Render (free, always online)

1. Push this folder to a GitHub repository.
2. On https://render.com choose **New > Blueprint** and pick the repository; `render.yaml` configures everything
   (free plan, `pip install -r requirements.txt`, `python app.py`). When `PORT` is set, the app listens on `0.0.0.0:$PORT`.
3. The public link is `https://site-weather-watch.onrender.com` (or similar).

Free Render services sleep after 15 minutes without visitors and wake on the next visit (about 1 minute).
Their disk is temporary, so after waking the app rebuilds the database from the archives and keeps collecting.
To avoid this, on Render the app visits its own small `/health` page (via `RENDER_EXTERNAL_URL`, set by Render) every
10 minutes, so it stays awake and keeps its database. External uptime pingers (e.g. cron-job.org) should also use
`https://site-weather-watch.onrender.com/health`, which returns just `ok`; the full page is too large for them.

**Rate limits.** Free weather APIs limit requests per IP address, and cloud hosts share IPs, so an archive API can
answer `429 Too Many Requests`. Every download is retried with back-off, and if an archive is still unavailable the
replay starts from the saved copy in `seed/` (labelled `..._saved_copy` in the Data & pipeline tab).
Refresh that copy with `python pipeline.py --save-seed`.

## Deploy to Hugging Face Spaces (requires HF PRO for Gradio Spaces)

1. Create a new Space at https://huggingface.co/new-space with SDK **Gradio**.
2. Upload `app.py`, `config.py`, `db.py`, `model.py`, `pipeline.py`, `sources.py`, `requirements.txt` and this `README.md`
   (the YAML header at the top configures the Space).
3. The Space builds and starts; the public link is `https://huggingface.co/spaces/<user>/<space-name>`.

Note: free Spaces have no persistent disk. If the Space restarts, it rebuilds the database from the archives and keeps collecting.

## Files

| File | Purpose |
|------|---------|
| `config.py` | stations, horizons, activity go/no-go rules |
| `sources.py` | API clients for the four sources |
| `db.py` | SQLite schema and helpers |
| `model.py` | self-correcting models (RLS, online logistic) |
| `pipeline.py` | collectors, backfill, predict/score/learn engine |
| `app.py` | Gradio dashboard |
| `seed/` | saved copy of both archives, used only if an archive API refuses |

## Libraries

gradio 6.32, pandas 3.1, numpy 2.5, plotly 7.2, requests 2.34 (pinned in `requirements.txt`).
