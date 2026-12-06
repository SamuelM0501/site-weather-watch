"""Site-Weather Watch: a live, self-correcting weather dashboard for construction sites.

Run locally:  python app.py   (then open http://127.0.0.1:7860)
"""
import json
import threading

import gradio as gr
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

import db
import pipeline
from config import ACTIVITIES, LEADS, LOCAL_TZ, STATIONS, VARIABLES

ALL = "All stations"
STATION_CHOICES = [(f"{v['name']} ({k})", k) for k, v in STATIONS.items()] + [(ALL, ALL)]
RANGES = {"Last 24 hours": 1, "Last 3 days": 3, "Last 7 days": 7, "Last 14 days": 14}
LEAD_CHOICES = [("All horizons (1-12 h)", 0)] + [(f"{h} h ahead", h) for h in (1, 3, 6, 12)]
VAR_CHOICES = [(v["label"], k) for k, v in VARIABLES.items()]
COLORS = {"actual": "#222222", "raw": "#E4572E", "corrected": "#1F77B4"}

STATUS = {"ready": False, "msg": "Starting up: building the database from the archives..."}


# ------------------------------------------------------------------ helpers
def to_local(s):
    return pd.to_datetime(s, utc=True).dt.tz_convert(LOCAL_TZ).dt.tz_localize(None)


def fmt_local(ts):
    return pd.Timestamp(ts, tz="UTC").tz_convert(LOCAL_TZ).strftime("%a %b %d, %H:%M")


def station_filter(station, alias=""):
    a = f"{alias}." if alias else ""
    if station == ALL:
        return "1=1", ()
    return f"{a}station_id = ?", (station,)


def since(days):
    return (pd.Timestamp.utcnow() - pd.Timedelta(days=days)).strftime("%Y-%m-%dT%H:00")


def load_scored(station, days, lead, var=None):
    where, params = station_filter(station)
    sql = f"SELECT * FROM predictions WHERE actual IS NOT NULL AND {where} AND target_time >= ?"
    params = params + (since(days),)
    if lead:
        sql += " AND lead_h = ?"
        params += (int(lead),)
    if var:
        sql += " AND variable = ?"
        params += (var,)
    df = db.query(sql, params)
    if not df.empty:
        df["t"] = to_local(df["target_time"])
    return df


def err(df, col):
    d = df[col] - df["actual"]
    return d.pow(2) if (df["variable"] == "rain").all() else d.abs()


def empty_fig(msg):
    fig = go.Figure()
    fig.add_annotation(text=msg, showarrow=False, font=dict(size=15))
    fig.update_layout(height=380, xaxis_visible=False, yaxis_visible=False, template="plotly_white")
    return fig


def not_ready():
    return None if STATUS["ready"] else STATUS["msg"]


# ------------------------------------------------------------------ planner
def latest_outlook(station):
    issued = db.query("SELECT MAX(issued_at) AS h FROM predictions WHERE station_id = ?", (station,))["h"][0]
    if issued is None:
        return None, None
    df = db.query("SELECT variable, target_time, lead_h, raw, corrected FROM predictions "
                  "WHERE station_id = ? AND issued_at = ?", (station, issued))
    wide = df.pivot_table(index=["target_time", "lead_h"], columns="variable", values=["raw", "corrected"]).reset_index()
    wide.columns = ["_".join(c).strip("_") for c in wide.columns]
    wide = wide.sort_values("target_time")
    wide["rain_pct"] = wide["corrected_rain"] * 100
    wide["raw_rain_pct"] = wide["raw_rain"] * 100
    return issued, wide


def windows(flags, times):
    """Return list of (start, end, hours) for consecutive True runs."""
    out, start = [], None
    for i, f in enumerate(list(flags) + [False]):
        if f and start is None:
            start = i
        if not f and start is not None:
            out.append((times[start], times[i - 1], i - start))
            start = None
    return out


def planner(station):
    if not_ready():
        return f"<p>{not_ready()}</p>", "", empty_fig(not_ready()), None
    if station == ALL:
        return planner_all()
    issued, w = latest_outlook(station)
    if w is None or w.empty:
        return "<p>No predictions yet.</p>", "", empty_fig("No predictions yet"), None
    obs = db.query("SELECT * FROM observations WHERE station_id = ? ORDER BY obs_time DESC LIMIT 1", (station,)).iloc[0]
    lt = to_local(w["target_time"])
    times = [t.strftime("%a %H:%M") for t in lt]

    table = pd.DataFrame({"Local time": times,
                          "Temp °C": w["corrected_temp"].round(1),
                          "Rain chance %": w["rain_pct"].round(0).astype(int),
                          "Wind km/h": w["corrected_wind"].round(0).astype(int)})
    recs = []
    for name, a in ACTIVITIES.items():
        ok = [a["rule"](t, p, v) for t, p, v in zip(w["corrected_temp"], w["rain_pct"], w["corrected_wind"])]
        table[name] = ["✅ go" if o else "❌ no" for o in ok]
        wins = [x for x in windows(ok, times) if x[2] >= 2]
        if wins:
            best = max(wins, key=lambda x: x[2])
            recs.append(f"- ✅ **{name}**: best window **{best[0]} → {best[1]}** ({best[2]} h). Rule: {a['text']}.")
        else:
            reason = []
            if w["rain_pct"].max() >= 40:
                reason.append(f"rain chance up to {w['rain_pct'].max():.0f} %")
            if w["corrected_temp"].min() < 5:
                reason.append(f"temperatures down to {w['corrected_temp'].min():.1f} °C")
            if w["corrected_wind"].max() > 30:
                reason.append(f"wind up to {w['corrected_wind'].max():.0f} km/h")
            recs.append(f"- ❌ **{name}**: no 2-hour window in the next 12 h ({', '.join(reason) or 'conditions marginal'}). "
                        f"Re-schedule or prepare protection (tarps, heating blankets, wind holds).")

    # forecast bias the model is currently correcting
    bias = db.query("SELECT AVG(actual - raw) AS b FROM predictions WHERE station_id=? AND variable='temp' "
                    "AND actual IS NOT NULL AND target_time >= ?", (station, since(3)))["b"][0]
    adj = (w["corrected_temp"] - w["raw_temp"]).mean()
    insight = (f"\n\n**What the model learned:** over the last 3 days the raw forecast here was on average "
               f"**{abs(bias or 0):.1f} °C too {'cold' if (bias or 0) > 0 else 'warm'}**; "
               f"the outlook above is adjusted by **{adj:+.1f} °C** on average.")

    age_h = (pd.Timestamp.utcnow().tz_localize(None) - pd.Timestamp(issued)).total_seconds() / 3600
    stale = " ⚠️ waiting for the next observation" if age_h > 3 else ""
    kpi = f"""
<div style="display:flex;gap:12px;flex-wrap:wrap">
  {kpi_card("Observed now", f"{obs.temp_c:.0f} °C", fmt_local(obs.obs_time))}
  {kpi_card("Wind now", f"{(obs.wind_kmh or 0):.0f} km/h", "sustained")}
  {kpi_card("Precipitation now", "Yes 🌧" if obs.precip else "No", obs.wx or "no weather reported")}
  {kpi_card("Outlook issued", fmt_local(issued), "corrected forecast" + stale)}
</div>"""

    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_bar(x=lt, y=w["rain_pct"], name="Rain chance % (corrected)", marker_color="rgba(31,119,180,0.35)", secondary_y=True)
    fig.add_scatter(x=lt, y=w["raw_temp"], name="Temp: raw forecast", line=dict(color=COLORS["raw"], dash="dot"))
    fig.add_scatter(x=lt, y=w["corrected_temp"], name="Temp: corrected", line=dict(color=COLORS["corrected"], width=3))
    fig.add_scatter(x=lt, y=w["corrected_wind"], name="Wind km/h (corrected)", line=dict(color="#6B8E23", dash="dash"))
    fig.add_hline(y=5, line=dict(color="grey", dash="dot"), annotation_text="5 °C concrete limit")
    fig.update_yaxes(title_text="°C  /  km/h", secondary_y=False)
    fig.update_yaxes(title_text="Rain chance %", range=[0, 100], secondary_y=True)
    fig.update_layout(height=420, template="plotly_white", title=f"Next 12 hours at {STATIONS[station]['name']}",
                      legend=dict(orientation="h", y=-0.2), margin=dict(t=50, b=10))
    return kpi, "\n".join(recs) + insight, fig, table


def planner_all():
    rows = []
    for st in STATIONS:
        _, w = latest_outlook(st)
        if w is None or w.empty:
            continue
        times = [t.strftime("%a %H:%M") for t in to_local(w["target_time"])]
        row = {"Station": STATIONS[st]["name"],
               "Temp range °C": f"{w['corrected_temp'].min():.0f} to {w['corrected_temp'].max():.0f}",
               "Max rain %": int(w["rain_pct"].max()), "Max wind km/h": int(w["corrected_wind"].max())}
        for name, a in ACTIVITIES.items():
            ok = [a["rule"](t, p, v) for t, p, v in zip(w["corrected_temp"], w["rain_pct"], w["corrected_wind"])]
            wins = windows(ok, times)
            row[name] = f"{max(wins, key=lambda x: x[2])[0]} ({max(x[2] for x in wins)} h)" if wins else "none"
        rows.append(row)
    df = pd.DataFrame(rows)
    md = ("Comparing all sites for the next 12 hours. Cells show the start of the longest workable window. "
          "Use this to move crews or equipment to the site with the best conditions.")
    return "", md, empty_fig("Pick a single station to see its hourly chart"), df


def kpi_card(title, value, sub):
    return (f'<div style="flex:1;min-width:160px;border:1px solid #ddd;border-radius:10px;padding:10px 14px">'
            f'<div style="font-size:12px;color:#666">{title}</div>'
            f'<div style="font-size:24px;font-weight:700">{value}</div>'
            f'<div style="font-size:12px;color:#888">{sub}</div></div>')


# ------------------------------------------------------------------ forecast vs actual
def fva(station, range_label, lead, var):
    if not_ready():
        return empty_fig(not_ready()), ""
    lead = int(lead) or 1  # one horizon at a time keeps the line readable
    df = load_scored(station, RANGES[range_label], lead, var)
    if df.empty:
        return empty_fig("No scored predictions in this range yet"), ""
    scale = 100 if var == "rain" else 1
    g = df.groupby("t")[["raw", "corrected", "actual"]].mean().sort_index() * scale
    fig = go.Figure()
    if var == "rain":
        fig.add_bar(x=g.index, y=g["actual"], name="Observed precipitation (100 = yes)",
                    marker_color="rgba(0,0,0,0.15)")
    else:
        fig.add_scatter(x=g.index, y=g["actual"], name="Observed (METAR)", line=dict(color=COLORS["actual"], width=2.5))
    fig.add_scatter(x=g.index, y=g["raw"], name="Raw Open-Meteo forecast", line=dict(color=COLORS["raw"], dash="dot"))
    fig.add_scatter(x=g.index, y=g["corrected"], name="Self-corrected forecast", line=dict(color=COLORS["corrected"]))
    live = df[df["mode"] == "live"]
    if not live.empty:
        fig.add_vrect(x0=live["t"].min(), x1=g.index.max(), fillcolor="rgba(46,204,113,0.10)", line_width=0,
                      annotation_text="live collection", annotation_position="top left")
    fig.update_layout(height=430, template="plotly_white", legend=dict(orientation="h", y=-0.15),
                      title=f"{VARIABLES[var]['label']}: predicted {lead} h ahead vs actual",
                      yaxis_title=VARIABLES[var]["label"], margin=dict(t=50))
    e_raw, e_cor = err(df, "raw").mean(), err(df, "corrected").mean()
    imp = (1 - e_cor / e_raw) * 100 if e_raw else 0
    md = (f"**{VARIABLES[var]['metric']}** for this view: raw forecast **{e_raw:.3f}**, "
          f"self-corrected **{e_cor:.3f}** → **{imp:+.0f} %** {'better' if imp > 0 else 'worse'} "
          f"({len(df):,} predictions scored).")
    return fig, md


# ------------------------------------------------------------------ self-correction
def learning(station, range_label, lead, var):
    if not_ready():
        return empty_fig(not_ready()), empty_fig(""), empty_fig(""), ""
    days = RANGES[range_label]
    df = load_scored(station, days, lead, var)
    if df.empty:
        return empty_fig("No scored predictions yet"), empty_fig(""), empty_fig(""), ""
    df["e_raw"], df["e_cor"] = err(df, "raw"), err(df, "corrected")
    h = df.groupby("t")[["e_raw", "e_cor"]].mean().sort_index()
    roll = h.rolling("24h", min_periods=3).mean()
    metric = VARIABLES[var]["metric"]

    f1 = go.Figure()
    f1.add_scatter(x=roll.index, y=roll["e_raw"], name="Raw forecast", line=dict(color=COLORS["raw"]))
    f1.add_scatter(x=roll.index, y=roll["e_cor"], name="Self-corrected", line=dict(color=COLORS["corrected"], width=3))
    f1.add_scatter(x=roll.index, y=roll["e_raw"], fill="tonexty", showlegend=False, line=dict(width=0),
                   fillcolor="rgba(31,119,180,0.10)", hoverinfo="skip")
    f1.update_layout(height=380, template="plotly_white", title=f"Rolling 24-hour error ({metric}): lower is better",
                     yaxis_title=metric, legend=dict(orientation="h", y=-0.15), margin=dict(t=50))

    # improvement by horizon (always all horizons)
    allh = load_scored(station, days, 0, var)
    allh["e_raw"], allh["e_cor"] = err(allh, "raw"), err(allh, "corrected")
    byl = allh.groupby("lead_h")[["e_raw", "e_cor"]].mean()
    byl["imp"] = (1 - byl["e_cor"] / byl["e_raw"]) * 100
    f2 = go.Figure(go.Bar(x=byl.index, y=byl["imp"], marker_color=np.where(byl["imp"] > 0, COLORS["corrected"], COLORS["raw"]),
                          text=byl["imp"].round(0).astype(int).astype(str) + "%", textposition="outside"))
    f2.update_layout(height=330, template="plotly_white", title="Error reduction by forecast horizon",
                     xaxis_title="Hours ahead", yaxis_title="% less error than raw", margin=dict(t=50))

    # model weights over time
    where, params = station_filter(station)
    ml = db.query(f"SELECT station_id, hour, n_updates, params FROM model_log WHERE {where} AND variable = ? AND hour >= ?",
                  params + (var, since(days)))
    f3 = go.Figure()
    if not ml.empty:
        p = pd.json_normalize(ml["params"].apply(json.loads))
        p["t"] = to_local(ml["hour"]).values
        p = p.groupby("t").mean(numeric_only=True)
        for c in p.columns:
            f3.add_scatter(x=p.index, y=p[c], name=c, mode="lines")
    f3.update_layout(height=330, template="plotly_white", title="Model weights after each update (how the model changes itself)",
                     legend=dict(orientation="h", y=-0.25), margin=dict(t=50))

    r = roll.dropna()
    md = ""
    if len(r) > 1:
        gap = (1 - r["e_cor"] / r["e_raw"]) * 100
        half = len(gap) // 2
        better = (h["e_cor"] < h["e_raw"]).mean()
        md = (f"**Last 24 h:** raw {metric} **{r['e_raw'].iloc[-1]:.3f}** vs self-corrected **{r['e_cor'].iloc[-1]:.3f}** "
              f"(**{gap.iloc[-1]:+.0f} %** less error). Average error reduction: first half of this window "
              f"**{gap.iloc[:half].mean():+.0f} %**, second half **{gap.iloc[half:].mean():+.0f} %**; "
              f"the corrected forecast beat the raw one in **{better:.0%}** of hours.\n\n"
              f"Every hour the newest observation is compared with every prediction that targeted it, and the "
              f"model weights are updated (recursive least squares for temperature & wind, online logistic "
              f"calibration for rain). Pick **Last 14 days** to see learning from a cold start (model starts as raw = corrected).")
    return f1, f2, f3, md


# ------------------------------------------------------------------ decision impact
def decision_impact(station, range_label, activity):
    if not_ready():
        return empty_fig(not_ready()), ""
    df = load_scored(station, RANGES[range_label], 0)
    if df.empty:
        return empty_fig("No scored predictions yet"), ""
    wide = df.pivot_table(index=["station_id", "issued_at", "target_time"], columns="variable",
                          values=["raw", "corrected", "actual"]).dropna()
    rule = ACTIVITIES[activity]["rule"]

    def decide(kind):
        t, p, w = wide[(kind, "temp")], wide[(kind, "rain")] * 100, wide[(kind, "wind")]
        return np.array([rule(a, b, c) for a, b, c in zip(t, p, w)])

    truth, raw, cor = decide("actual"), decide("raw"), decide("corrected")
    rows = []
    for name, d in [("Raw forecast", raw), ("Self-corrected", cor)]:
        rows.append({"Forecast": name, "Correct calls": (d == truth).sum(),
                     "False GO (crew sent, weather bad)": (d & ~truth).sum(),
                     "False NO-GO (work day lost)": (~d & truth).sum()})
    r = pd.DataFrame(rows)
    fig = go.Figure()
    for col, color in [("False GO (crew sent, weather bad)", "#E4572E"), ("False NO-GO (work day lost)", "#F2A541")]:
        fig.add_bar(x=r["Forecast"], y=r[col], name=col, marker_color=color, text=r[col], textposition="auto")
    fig.update_layout(barmode="group", height=380, template="plotly_white", yaxis_title="Wrong decisions (hour-forecasts)",
                      title=f"{activity}: wrong go/no-go calls, raw vs self-corrected", margin=dict(t=50))
    n = len(truth)
    saved = (r.iloc[0, 2] + r.iloc[0, 3]) - (r.iloc[1, 2] + r.iloc[1, 3])
    md = (f"Out of **{n:,}** hourly go/no-go calls ({ACTIVITIES[activity]['text']}), the self-corrected forecast made "
          f"**{abs(saved):,}** {'fewer' if saved >= 0 else 'more'} wrong calls than the raw forecast. "
          f"Raw accuracy {r.iloc[0, 1] / n:.1%} vs corrected {r.iloc[1, 1] / n:.1%}. "
          f"Actual conditions allowed this work in {truth.mean():.0%} of hours.")
    return fig, md


# ------------------------------------------------------------------ data tab
def data_status():
    counts = db.query("""
        SELECT 'observations' AS tbl, source, COUNT(*) AS rows, MIN(obs_time) AS first, MAX(obs_time) AS last FROM observations GROUP BY source
        UNION ALL SELECT 'forecasts', source, COUNT(*), MIN(valid_time), MAX(valid_time) FROM forecasts GROUP BY source
        UNION ALL SELECT 'predictions', mode, COUNT(*), MIN(target_time), MAX(target_time) FROM predictions GROUP BY mode""")
    log = db.query("SELECT fetched_at, source, rows, status FROM fetch_log ORDER BY fetched_at DESC LIMIT 12")
    return counts, log, f"**Status:** {STATUS['msg']}"


def refresh_all(station, range_label, lead, var, activity):
    return (*planner(station), *fva(station, range_label, lead, var),
            *learning(station, range_label, lead, var), *decision_impact(station, range_label, activity), *data_status())


# ------------------------------------------------------------------ layout
INTRO = """
# 🏗️ Site-Weather Watch: Lower Mainland & Victoria
**Who it is for:** construction superintendents and project managers in Metro Vancouver, the Fraser Valley and Victoria.
**Decisions it supports:** *in the next 12 hours, can we pour concrete, run the crane, roof or paint, and should crews be called in?*

**The problem:** free weather forecasts come from global models that carry local errors (coastal fog, cold air in the valley,
canyon outflow winds). A forecast that is 2 °C too warm or misses the wind can mean a ruined pour or an idle crane crew.
**The solution here:** the dashboard combines Open-Meteo forecasts with real airport observations (NOAA METAR),
stores them in one database, and **learns each site's forecast errors every hour**, correcting its predictions as new data arrives.
"""


def build():
    with gr.Blocks(title="Site-Weather Watch") as demo:
        gr.Markdown(INTRO)
        with gr.Row():
            station = gr.Dropdown(STATION_CHOICES, value="CYVR", label="Station / site")
            rng = gr.Dropdown(list(RANGES), value="Last 7 days", label="Date range")
            lead = gr.Dropdown(LEAD_CHOICES, value=3, label="Forecast horizon")
            var = gr.Radio(VAR_CHOICES, value="temp", label="Variable")
        with gr.Tabs():
            with gr.Tab("1 · Site planner (next 12 h)"):
                kpi = gr.HTML()
                recs = gr.Markdown()
                plan_fig = gr.Plot()
                plan_tbl = gr.Dataframe(label="Hour-by-hour go / no-go (corrected forecast)", wrap=True)
            with gr.Tab("2 · Forecast vs actual"):
                fva_md = gr.Markdown()
                fva_fig = gr.Plot()
            with gr.Tab("3 · Self-correction"):
                gr.Markdown("How the model corrects itself: each new observation updates the model, and the error falls.")
                learn_md = gr.Markdown()
                learn_fig = gr.Plot()
                with gr.Row():
                    lead_fig = gr.Plot()
                    weight_fig = gr.Plot()
            with gr.Tab("4 · Decision impact"):
                activity = gr.Dropdown(list(ACTIVITIES), value="Concrete pour", label="Activity")
                dec_md = gr.Markdown()
                dec_fig = gr.Plot()
            with gr.Tab("5 · Data & pipeline"):
                status_md = gr.Markdown()
                gr.Markdown("""**Sources (all free, no API key):**
1. **Open-Meteo Forecast API**: live hourly forecasts, downloaded every 10 min (`forecasts`, issued_at = download hour)
2. **Open-Meteo Historical Forecast API**: archived forecasts used to replay the last 14 days (`forecasts`, issued_at = 'archive')
3. **NOAA Aviation Weather Center METAR API**: live airport observations (`observations`, source = aviationweather)
4. **Iowa Environmental Mesonet METAR archive**: past observations for the replay (`observations`, source = iem_archive)

All of it lives in one SQLite database: `stations`, `observations`, `forecasts`, `predictions` (every prediction + its actual),
`model_log` (model weights after every update), `engine_state`, `fetch_log`.""")
                counts = gr.Dataframe(label="Database contents")
                fetches = gr.Dataframe(label="Latest collector runs (UTC)")

        outputs = [kpi, recs, plan_fig, plan_tbl, fva_fig, fva_md, learn_fig, lead_fig, weight_fig, learn_md,
                   dec_fig, dec_md, counts, fetches, status_md]
        inputs = [station, rng, lead, var, activity]
        for c in inputs:
            c.change(refresh_all, inputs, outputs)
        demo.load(refresh_all, inputs, outputs)
        gr.Timer(120).tick(refresh_all, inputs, outputs)  # near real-time auto refresh
        gr.Markdown("_Auto-refreshes every 2 minutes. New observations arrive hourly; the collector polls every 10 minutes._")
    return demo


def start_background():
    def run():
        try:
            pipeline.ensure_database()
            STATUS["msg"] = "Database ready. Collecting live data."
            STATUS["ready"] = True
        except Exception as e:  # keep the dashboard and the collector alive
            import traceback
            traceback.print_exc()
            STATUS["msg"] = f"Start-up error: {e}. Retrying with live data."
        pipeline.collector_loop()
    db.init_db()
    if db.query("SELECT COUNT(*) AS n FROM predictions")["n"][0] > 0:
        STATUS["ready"] = True
        STATUS["msg"] = "Database ready. Collecting live data."
    threading.Thread(target=run, daemon=True).start()


def keep_awake(every_sec=600):
    """Free Render services sleep after 15 min without visits, and their disk is wiped on restart.
    Render sets RENDER_EXTERNAL_URL; visiting our own public link every 10 min keeps the service awake."""
    import os
    import time
    import requests
    url = os.environ.get("RENDER_EXTERNAL_URL")
    if not url:
        return

    def ping():
        while True:
            time.sleep(every_sec)
            try:
                requests.get(url.rstrip("/") + "/health", timeout=30)
            except requests.RequestException as e:
                print("keep-awake ping failed:", e, flush=True)
    threading.Thread(target=ping, daemon=True).start()


start_background()
keep_awake()
demo = build()

if __name__ == "__main__":
    import os
    import sys
    # `python app.py --share` creates a public *.gradio.live link (hosted through Gradio).
    # On a cloud host (Render, Koyeb, ...) the PORT variable is set: listen on all interfaces.
    port = os.environ.get("PORT")
    if port:
        # Serve the dashboard plus a tiny /health page: uptime pingers (cron-job.org) and the
        # keep-awake thread fetch /health instead of the full dashboard page.
        import uvicorn
        from fastapi import FastAPI
        from fastapi.responses import PlainTextResponse
        server = FastAPI()
        server.add_api_route("/health", lambda: PlainTextResponse("ok"), methods=["GET", "HEAD"])
        server = gr.mount_gradio_app(server, demo, path="/")
        uvicorn.run(server, host="0.0.0.0", port=int(port))
    else:
        demo.launch(share="--share" in sys.argv)
