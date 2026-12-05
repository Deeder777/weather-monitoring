"""Local Streamlit dashboard for the weather project.

Run:  py -3.13 -m streamlit run dashboard.py
Reads weather.sqlite (the live database from the data branch). If it is missing, it uses the bundled
offline snapshot data/weather_snapshot.sqlite. "Collect, save and estimate" collects a new live record
into post_collection.sqlite, which is never part of the assessed dataset or results.
"""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

import compare_cities
import models
import queries
import weather

ROOT = Path(__file__).resolve().parent
LIVE_DB, SNAPSHOT_DB = ROOT / "weather.sqlite", ROOT / "data" / "weather_snapshot.sqlite"
RUNS_DB = ROOT / "results" / "model_runs.sqlite"
CITIES = ["Tashkent", "Samarkand", "Bukhara"]
COLORS = ["#2a78d6", "#eb6834", "#1baf7a"]          # same colour per city as in charts.py
CITY_COLOR = dict(zip(CITIES, COLORS))
CITY_SCALE = alt.Scale(domain=CITIES, range=COLORS)
VARIABLES = {"temp_c": "Temperature (°C)", "humidity_pct": "Relative humidity (%)",
             "wind_kmh": "Wind speed (km/h)", "pressure_hpa": "Surface pressure (hPa)"}
NICE = {"city": "City", "tashkent_time": "Tashkent time", "time": "Tashkent time", "temp_c": "Temp (°C)",
        "humidity_pct": "Humidity (%)", "wind_kmh": "Wind (km/h)", "pressure_hpa": "Pressure (hPa)",
        "readings": "Readings", "mean_temp": "Mean temp (°C)", "min_temp": "Min (°C)", "max_temp": "Max (°C)",
        "mean_humidity": "Mean humidity (%)", "mean_wind": "Mean wind (km/h)", "tashkent_day": "Day",
        "matched_hours": "Matched hours", "mean_difference_c": "Tashkent − Samarkand (°C)"}
TARGETS = [("Unique records", 450, 504, "minimum 450 of 504 possible"),
           ("Days with data", 20, 21, "minimum 20 of 21 days"),
           ("One-hour pairs", 300, 441, "minimum 300 of 441 possible")]
MODEL_NAMES = {"persistence": "Persistence (baseline)", "ridge": "Ridge regression", "forest": "Random forest"}

st.set_page_config(page_title="Weather monitoring – Tashkent, Samarkand, Bukhara", page_icon="🌤️",
                   layout="wide")
st.markdown("""<style>
.block-container {padding-top: 2rem; max-width: 1300px;}
.city-dot {display:inline-block; width:.7rem; height:.7rem; border-radius:50%; margin-right:.4rem;}
.big-temp {font-size: 2.4rem; font-weight: 700; line-height: 1.1; margin: .2rem 0;}
.muted {opacity: .7; font-size: .9rem;}
</style>""", unsafe_allow_html=True)


# ---------- data ----------
def database_path():
    return LIVE_DB if LIVE_DB.exists() else SNAPSHOT_DB if SNAPSHOT_DB.exists() else None


@st.cache_data
def load_readings(path):
    with closing(sqlite3.connect(path)) as db:
        df = pd.read_sql_query("SELECT city, source_utc, temp_c, humidity_pct, wind_kmh, pressure_hpa "
                               "FROM weather_readings", db)
    df["time"] = pd.to_datetime(df["source_utc"].str.rstrip("Z")) + pd.Timedelta(hours=5)
    df["day"] = df["time"].dt.date
    return df.sort_values(["time", "city"])


@st.cache_data
def run_query(path, number):
    with closing(sqlite3.connect(path)) as db:
        names, rows = queries.run(db, number)
    return pd.DataFrame(rows, columns=names)


@st.cache_data
def city_comparison(path):
    """Question 2 exactly as pre-registered (compare_cities.py), for display."""
    with closing(sqlite3.connect(path)) as db:
        days = compare_cities.daily_differences(db)
    return compare_cities.analyse([v for _, _, v in days])


@st.cache_data
def model_results():
    """The first, reported test evaluation from the model_runs table."""
    if not RUNS_DB.exists():
        return None
    with closing(sqlite3.connect(RUNS_DB)) as db:
        df = pd.read_sql_query("SELECT run_utc, feature_set, model, mae, rmse, mean_error FROM model_runs", db)
    return df[df["run_utc"] == df["run_utc"].min()]


@st.cache_resource
def deployment_model(path):
    """Ridge regression with the committed setting, refitted on ALL collected pairs.
    Used only for the next-hour estimate; the reported evaluation is the one-time test in results/."""
    selection = json.loads(models.SELECTION.read_text(encoding="utf-8"))
    setting = selection["chosen"]["full"]["ridge"]["setting"]
    with closing(sqlite3.connect(path)) as db:
        pairs = models.load_pairs(db)
    model = models.make_model("ridge", setting)
    model.fit(models.features(pairs, "full"), models.target(pairs))
    return model, setting, len(pairs)


def previous_temp(df, city, time):
    match = df[(df["city"] == city) & (df["time"] == time - pd.Timedelta(hours=1))]
    return None if match.empty else float(match["temp_c"].iloc[0])


def estimate(model, reading, before):
    """Next-hour estimate for one reading (dict with city, hour, temp_c, humidity_pct, wind_kmh, pressure_hpa)."""
    row = dict(city=reading["city"], hour=reading["hour"], temp=reading["temp_c"], hum=reading["humidity_pct"],
               wind=reading["wind_kmh"], pres=reading["pressure_hpa"],
               change=reading["temp_c"] - before if before is not None else 0.0,
               no_previous=0 if before is not None else 1)
    return float(model.predict(models.features([row], "full"))[0])


# ---------- display helpers ----------
def nice(df):
    return df.rename(columns={k: v for k, v in NICE.items() if k in df.columns})


def city_line(df, y, title, x="time", per_day=False):
    """Line per city. per_day=True draws a separate segment for each day, so no line crosses the night
    (nothing was measured between 15:00 and 08:00)."""
    extra = {"detail": "day_label:N"} if per_day else {}
    if per_day:
        df = df.assign(day_label=df["day"].astype(str)).drop(columns="day")
    x_enc = alt.X(x, title=None, axis=alt.Axis(format="%d %b", labelAngle=0)) if x == "time" else \
        alt.X(x, title=None, axis=alt.Axis(labelAngle=0))
    return (alt.Chart(df).mark_line(strokeWidth=2, point=alt.OverlayMarkDef(size=28))
            .encode(x=x_enc, y=alt.Y(y, title=title, scale=alt.Scale(zero=False)), **extra,
                    color=alt.Color("city:N", scale=CITY_SCALE, legend=alt.Legend(title=None, orient="top")),
                    tooltip=["city", alt.Tooltip(x, title="Time"), alt.Tooltip(y, format=".1f", title=title)])
            .properties(height=320))


def city_card(col, city, title, value, lines):
    with col.container(border=True):
        st.markdown(f"<span class='city-dot' style='background:{CITY_COLOR[city]}'></span>**{city}**",
                    unsafe_allow_html=True)
        st.markdown(f"<div class='muted'>{title}</div><div class='big-temp'>{value}</div>", unsafe_allow_html=True)
        body = "".join(f"<div class='muted'>{line}</div>" for line in lines)
        st.markdown(f"<div style='padding-bottom:.4rem'>{body}</div>", unsafe_allow_html=True)


# ---------- page ----------
path = database_path()
st.title("🌤️ Live weather monitoring")
st.caption("Tashkent · Samarkand · Bukhara — hourly, 08:00–15:00 Tashkent time, 1–21 Nov 2026. "
           "Weather data by [Open-Meteo.com](https://open-meteo.com/) (CC BY 4.0); values are model-derived "
           "estimates, not station measurements.")
if path is None:
    st.error("No database found. Run `git fetch origin data` and "
             "`git restore --source=origin/data -- weather.sqlite`, or add the offline snapshot.")
    st.stop()
st.caption(f"Data source: `{path.relative_to(ROOT)}`" + (" — offline snapshot" if path == SNAPSHOT_DB else ""))

df = load_readings(str(path))
overview, compare, history, quality, nexthour = st.tabs(
    ["Overview", "City comparison", "History", "Collection quality", "Next-hour estimate"])

# ---------- Overview ----------
with overview:
    pairs = int(run_query(str(path), 5)["pairs"].sum())
    values = [len(df), df["day"].nunique(), pairs]
    cols = st.columns(3)
    for col, (label, minimum, maximum, note), value in zip(cols, TARGETS, values):
        with col.container(border=True):
            st.metric(label, value, delta=f"{value - minimum:+d} vs target", help=note)
            st.progress(min(value / maximum, 1.0), text=note)

    st.subheader("Latest reading")
    latest = run_query(str(path), 1).set_index("city")
    cols = st.columns(3)
    for col, city in zip(cols, CITIES):
        r = latest.loc[city]
        city_card(col, city, f"{pd.to_datetime(r['tashkent_time']):%d %b %Y, %H:%M}", f"{r['temp_c']:.1f} °C",
                  [f"Humidity {r['humidity_pct']:.0f}% · Wind {r['wind_kmh']:.1f} km/h",
                   f"Surface pressure {r['pressure_hpa']:.1f} hPa"])

    st.subheader("Key findings")
    q2 = city_comparison(str(path))
    runs = model_results()
    f1, f2, f3 = st.columns(3)
    with f1.container(border=True):
        st.markdown("**Daytime warming**")
        st.markdown("On average temperature rose by about **8 °C** between 08:00 and 14:00 in all three cities.")
    with f2.container(border=True):
        st.markdown("**Tashkent vs Samarkand**")
        st.markdown(f"No clear difference: mean **{q2['mean']:+.2f} °C**, 95% CI "
                    f"**{q2['t_ci'][0]:+.2f} to {q2['t_ci'][1]:+.2f} °C** ({q2['n']} days).")
    with f3.container(border=True):
        st.markdown("**Next-hour temperature**")
        if runs is not None:
            mae = runs[runs["feature_set"] == "full"].set_index("model")["mae"]
            st.markdown(f"Ridge regression error **{mae['ridge']:.2f} °C** vs **{mae['persistence']:.2f} °C** "
                        "for “no change” on the five held-out days.")
    st.info("Records are repeated hourly readings of three cities, not independent observations. "
            "All results are exploratory and apply only to these cities, dates and daytime hours.")

# ---------- City comparison ----------
with compare:
    counts = df.groupby("time")["city"].transform("count")
    matched = df[(counts == 3) & (df["time"].dt.minute == 0)].copy()
    matched["hour"] = matched["time"].dt.strftime("%H:00")
    profile = matched.groupby(["city", "hour"], as_index=False)["temp_c"].mean()
    st.subheader("Average temperature by hour")
    st.altair_chart(city_line(profile, "temp_c", "Mean temperature (°C)", x="hour:O"), width="stretch")
    st.subheader("Matched daytime summary")
    st.caption("Only hours where all three cities have a reading.")
    st.dataframe(nice(run_query(str(path), 2)), hide_index=True, width="stretch")

    st.subheader("Tashkent − Samarkand, one difference per day")
    q2 = city_comparison(str(path))
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Mean difference", f"{q2['mean']:+.2f} °C", help="Tashkent minus Samarkand, mean of daily means")
    m2.metric("95% confidence interval", f"{q2['t_ci'][0]:+.2f} to {q2['t_ci'][1]:+.2f} °C")
    m3.metric("Paired t-test", f"p = {q2['t_p']:.3f}", help=f"t({q2['n'] - 1}) = {q2['t']:.2f}")
    m4.metric("Qualifying days", q2["n"], help="Days with at least 6 matched hours")
    diff = run_query(str(path), 4)
    diff["warmer"] = diff["mean_difference_c"].map(lambda v: "Tashkent warmer" if v >= 0 else "Samarkand warmer")
    bars = alt.Chart(diff).mark_bar(cornerRadius=3).encode(
        x=alt.X("tashkent_day:O", title=None, timeUnit="monthdate", axis=alt.Axis(format="%d %b", labelAngle=0)),
        y=alt.Y("mean_difference_c:Q", title="Tashkent − Samarkand (°C)"),
        color=alt.Color("warmer:N", scale=alt.Scale(domain=["Tashkent warmer", "Samarkand warmer"],
                                                    range=["#2a78d6", "#e34948"]),
                        legend=alt.Legend(title=None, orient="top")),
        tooltip=[alt.Tooltip("tashkent_day", title="Day"), alt.Tooltip("matched_hours", title="Matched hours"),
                 alt.Tooltip("mean_difference_c", title="Difference (°C)")])
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="#898781").encode(y="y:Q")
    st.altair_chart((bars + zero).properties(height=300), width="stretch")
    st.caption("No clear difference was found over these 20 days; this does not show that there is none.")
    report = ROOT / "results" / "q2_city_comparison.txt"
    if report.exists():
        with st.expander("Full statistical output (assumption checks, Wilcoxon, bootstrap, robustness)"):
            st.code(report.read_text(encoding="utf-8"), language=None)

# ---------- History ----------
with history:
    first, last = df["day"].min(), df["day"].max()
    with st.container(border=True):
        c1, c2, c3 = st.columns([2, 2, 3])
        chosen = c1.multiselect("Cities", CITIES, default=CITIES)
        variable = c2.selectbox("Variable", list(VARIABLES), format_func=VARIABLES.get)
        start, end = c3.slider("Dates", min_value=first, max_value=last, value=(first, last), format="DD MMM")
    view = df[df["city"].isin(chosen) & (df["day"] >= start) & (df["day"] <= end)]
    if view.empty:
        st.warning("No readings for this selection.")
    else:
        st.altair_chart(city_line(view, variable, VARIABLES[variable], per_day=True).properties(height=400),
                        width="stretch")
        st.caption("Each day is drawn separately: nothing was measured between 15:00 and 08:00.")
        with st.expander(f"Show the {len(view)} readings as a table"):
            st.dataframe(nice(view[["city", "time", "temp_c", "humidity_pct", "wind_kmh", "pressure_hpa"]]),
                         hide_index=True, width="stretch", height=300)

# ---------- Collection quality ----------
with quality:
    expected = {(c, datetime(2026, 11, 1 + d, h)) for c in CITIES for d in range(21) for h in range(8, 16)}
    have = {(r.city, r.time.to_pydatetime()) for r in df.itertuples()}
    missing = sorted(expected - have, key=lambda x: (x[1], CITIES.index(x[0])))
    q3 = run_query(str(path), 3)
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Saved readings", int(q3["saved"].sum()))
    k2.metric("Missing hourly slots", len(missing), help="City-hours with no reading exactly on the hour")
    k3.metric("Retries", int(q3["retry"].sum()), help="Failed attempts that were retried")
    k4.metric("Errors", int(q3["error"].sum()), help="Attempts that failed after all retries")

    st.subheader("Coverage: cities saved per hour")
    on_hour = df[df["time"].dt.minute == 0]
    grid = pd.DataFrame([(d, h) for d in pd.date_range("2026-11-01", periods=21) for h in range(8, 16)],
                        columns=["day", "hour"])
    got = on_hour.groupby([on_hour["time"].dt.normalize(), on_hour["time"].dt.hour]).size()
    grid["cities"] = [int(got.get((d, h), 0)) for d, h in zip(grid["day"], grid["hour"])]
    grid["hour"] = grid["hour"].map(lambda h: f"{h:02d}:00")
    heat = alt.Chart(grid).mark_rect(cornerRadius=2, stroke="#ffffff", strokeWidth=1).encode(
        x=alt.X("day:O", title=None, timeUnit="monthdate", axis=alt.Axis(format="%d %b", labelAngle=0)),
        y=alt.Y("hour:O", title=None),
        color=alt.Color("cities:O", scale=alt.Scale(domain=[0, 1, 2, 3],
                                                    range=["#e34948", "#f3b9a6", "#9ec5ee", "#2a78d6"]),
                        legend=alt.Legend(title="Cities saved", orient="top")),
        tooltip=[alt.Tooltip("day:T", format="%d %b"), "hour", alt.Tooltip("cities", title="Cities saved")])
    st.altair_chart(heat.properties(height=260), width="stretch")
    st.caption("Blue = all three cities saved on the hour. 1 Nov morning: GitHub's schedule did not fire. "
               "18 Nov 15:00: two cities saved late (15:15), so they do not count as on the hour.")

    st.subheader("Failed attempts per day")
    q3["failed"] = q3["retry"] + q3["error"]
    st.altair_chart(alt.Chart(q3).mark_bar(cornerRadius=3, color="#d03b3b").encode(
        x=alt.X("tashkent_day:O", title=None, timeUnit="monthdate", axis=alt.Axis(format="%d %b", labelAngle=0)),
        y=alt.Y("failed:Q", title="Retries + errors"),
        tooltip=[alt.Tooltip("tashkent_day", title="Day"), "retry", "error"]).properties(height=220),
        width="stretch")
    st.caption("Mostly connection timeouts to Open-Meteo. Missed hours are never filled in or invented.")
    with st.expander("Daily collection log and missing slots"):
        st.dataframe(q3.drop(columns="failed"), hide_index=True, width="stretch")
        st.dataframe(pd.DataFrame([(t.strftime("%Y-%m-%d %H:%M"), c) for c, t in missing],
                                  columns=["Tashkent time", "City"]), hide_index=True, width="stretch")

# ---------- Next-hour estimate ----------
with nexthour:
    if not models.SELECTION.exists():
        st.warning("No committed model settings yet (results/q3_selection.json). Run `py -3.13 models.py select`.")
        st.stop()
    model, setting, n_pairs = deployment_model(str(path))
    runs = model_results()
    if runs is not None:
        st.subheader("How accurate is each method? (held-out test, 17–21 Nov)")
        full = runs[runs["feature_set"] == "full"].copy()
        full["Method"] = full["model"].map(MODEL_NAMES)
        base = float(full.loc[full["model"] == "persistence", "mae"].iloc[0])
        left, right = st.columns([3, 2])
        with left:
            st.altair_chart(alt.Chart(full).mark_bar(cornerRadius=3).encode(
                y=alt.Y("Method:N", title=None, sort=list(MODEL_NAMES.values()), axis=alt.Axis(labelLimit=220)),
                x=alt.X("mae:Q", title="Mean absolute error (°C) — lower is better"),
                color=alt.Color("model:N", scale=alt.Scale(domain=list(MODEL_NAMES),
                                                           range=["#898781", "#2a78d6", "#1baf7a"]), legend=None),
                tooltip=["Method", alt.Tooltip("mae", format=".3f", title="MAE"),
                         alt.Tooltip("rmse", format=".3f", title="RMSE")]).properties(height=170), width="stretch")
        with right:
            table = full[["Method", "mae", "rmse", "mean_error"]].rename(
                columns={"mae": "MAE (°C)", "rmse": "RMSE (°C)", "mean_error": "Mean error (°C)"}).round(3)
            st.dataframe(table, hide_index=True, width="stretch")
            ridge = float(full.loc[full["model"] == "ridge", "mae"].iloc[0])
            st.caption(f"Ridge regression: {(base - ridge) / base * 100:.0f}% lower error than persistence on 103 "
                       "test pairs. Five test days cannot support a significance claim.")

    st.subheader("Try the model on a stored reading")
    st.caption(f"Ridge regression (alpha = {setting['alpha']}), refitted on all {n_pairs} collected pairs. "
               "The accuracy above comes from the one-time test, not from this refit.")
    times = sorted({t for t in df["time"] if t.minute == 0 and t.hour in models.INPUT_HOURS}, reverse=True)
    when = st.selectbox("Input reading (Tashkent time)", times, format_func=lambda t: f"{t:%d %b %Y, %H:%M}")
    cols = st.columns(3)
    for col, city in zip(cols, CITIES):
        row = df[(df["city"] == city) & (df["time"] == when)]
        if row.empty:
            city_card(col, city, "No reading at this time", "–", [])
            continue
        r = row.iloc[0]
        value = estimate(model, dict(city=city, hour=int(when.hour), **r[list(VARIABLES)].to_dict()),
                         previous_temp(df, city, when))
        actual = df[(df["city"] == city) & (df["time"] == when + pd.Timedelta(hours=1))]
        city_card(col, city, f"Estimate for {when + pd.Timedelta(hours=1):%H:%M}", f"{value:.1f} °C",
                  [f"Now ({when:%H:%M}): {r['temp_c']:.1f} °C · persistence says {r['temp_c']:.1f} °C",
                   f"Actual: {actual['temp_c'].iloc[0]:.1f} °C" if not actual.empty else "Actual: no later reading"])

    st.subheader("Collect a new record now")
    with st.container(border=True):
        st.caption("Runs the same collector, validation and storage code as the assessed collection, but saves to "
                   "`post_collection.sqlite`. These records are never part of the assessed dataset or results. "
                   "Needs internet.")
        if st.button("Collect, save and estimate", type="primary"):
            with closing(weather.connect(weather.CHECK_DB)) as cdb:
                with st.spinner("Requesting Open-Meteo for three cities…"):
                    statuses = weather.check_batch(cdb)
                rows = pd.read_sql_query(
                    "SELECT w.city, w.source_utc, w.temp_c, w.humidity_pct, w.wind_kmh, w.pressure_hpa, "
                    "r.collected_utc FROM weather_readings w JOIN collection_runs r ON r.id = w.run_id "
                    "WHERE w.source_utc = (SELECT max(source_utc) FROM weather_readings WHERE city = w.city)", cdb)
            cols = st.columns(3)
            for col, city in zip(cols, CITIES):
                row = rows[rows["city"] == city]
                if statuses[city] == "error" or row.empty:
                    city_card(col, city, "Collection failed (logged)", "–", ["Check the internet connection."])
                    continue
                r = row.iloc[0]
                local = datetime.strptime(r["source_utc"], "%Y-%m-%dT%H:%MZ") + timedelta(hours=5)
                lines = [f"Status: {statuses[city]} · reading at {local:%d %b %H:%M}",
                         f"Humidity {r['humidity_pct']:.0f}% · Wind {r['wind_kmh']:.1f} km/h"]
                if local.hour in models.INPUT_HOURS:
                    value = estimate(model, dict(city=city, hour=local.hour, temp_c=r["temp_c"],
                                                 humidity_pct=r["humidity_pct"], wind_kmh=r["wind_kmh"],
                                                 pressure_hpa=r["pressure_hpa"]), None)
                    lines.append(f"Estimate for {local + timedelta(hours=1):%H:%M}: <b>{value:.1f} °C</b>")
                else:
                    lines.append("Outside 08:00–14:00, so no estimate")
                city_card(col, city, "New reading", f"{r['temp_c']:.1f} °C", lines)
            st.caption("Saved → read back from the database → estimate. 'duplicate' means Open-Meteo has not "
                       "published a newer 15-minute value since the last collection.")
