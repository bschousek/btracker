"""Polar 'flight so far' map for a balloon, from pico.db.

  python polar.py [--balloon Bernie] [--out file.png] [--no-forecast]
"""
import argparse
import math
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import cartopy.crs as ccrs
import cartopy.feature as cfeature

import db

LAP_COLORS = ["#2f7fd8", "#c2410c", "#6d4fd8", "#15803d", "#b45309", "#be185d"]
LAND, OCEAN, EDGE = "#f3ecdc", "#e3e9ea", "#8a8473"


def unwrap(lons, lon0):
    """Continuous eastward longitude, starting near lon0."""
    out, prev = [], lon0
    for lo in lons:
        d = (lo - prev + 180) % 360 - 180
        prev = prev + d
        out.append(prev)
    return out


def lap_of(ulon, lon0):
    return max(0, int(math.floor((ulon - lon0) / 360.0)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--balloon")
    ap.add_argument("--out")
    ap.add_argument("--no-forecast", action="store_true")
    a = ap.parse_args()

    con = db.connect()
    b = db.balloon(con, a.balloon) if a.balloon else db.default_balloon(con)
    tz = ZoneInfo(b["display_tz"] or "UTC")

    fixes = con.execute(
        "SELECT id, slot_utc, lat, lon FROM transmission WHERE balloon_id=? "
        "AND pos_flag IS NULL AND lat IS NOT NULL ORDER BY slot_utc", (b["id"],)).fetchall()
    lon0 = b["launch_lon"]
    ul = unwrap([f["lon"] for f in fixes], lon0)
    t_of = [f["slot_utc"] for f in fixes]

    def lap_at(t):  # lap of the fix at or before t
        i = max(0, sum(1 for x in t_of if x <= t) - 1)
        return lap_of(ul[i], lon0)

    proj = ccrs.Orthographic(central_longitude=-40, central_latitude=62)
    fig = plt.figure(figsize=(8, 8.6), dpi=150, facecolor="#faf6ee")
    ax = fig.add_axes([0.05, 0.07, 0.90, 0.84], projection=proj)
    ax.set_global()
    ax.add_feature(cfeature.OCEAN.with_scale("110m"), facecolor=OCEAN)
    ax.add_feature(cfeature.LAND.with_scale("50m"), facecolor=LAND, edgecolor="none")
    ax.add_feature(cfeature.COASTLINE.with_scale("50m"), edgecolor=EDGE, linewidth=0.4)
    ax.add_feature(cfeature.BORDERS.with_scale("50m"), edgecolor=EDGE, linewidth=0.3)
    ax.gridlines(color="#b8bcb8", linewidth=0.4, alpha=0.6)
    ax.spines["geo"].set_edgecolor("#222")
    pc, geo = ccrs.PlateCarree(), ccrs.Geodetic()

    # overnight gaps: newest track per gap (adjusted if there is one)
    gaps = con.execute("SELECT id, start_utc, end_utc FROM gap WHERE balloon_id=?",
                       (b["id"],)).fetchall()
    for g in gaps:
        tr = con.execute(
            "SELECT id FROM gap_track WHERE gap_id=? "
            "ORDER BY (kind='adjusted') DESC, version DESC LIMIT 1", (g["id"],)).fetchone()
        if not tr:
            continue
        pts = con.execute("SELECT lat, lon FROM gap_point WHERE gap_track_id=? ORDER BY time_utc",
                          (tr["id"],)).fetchall()
        if g["end_utc"] is None:      # open gap: forecast, drawn below
            continue
        col = LAP_COLORS[lap_at(g["start_utc"]) % len(LAP_COLORS)]
        ax.plot([p["lon"] for p in pts], [p["lat"] for p in pts], transform=geo,
                color=col, lw=1.1, ls=(0, (4, 3)), zorder=3)

    # heard positions, coloured by lap
    laps = [lap_of(u, lon0) for u in ul]
    for k in sorted(set(laps)):
        xs = [f["lon"] for f, l in zip(fixes, laps) if l == k]
        ys = [f["lat"] for f, l in zip(fixes, laps) if l == k]
        ax.scatter(xs, ys, s=10, color=LAP_COLORS[k % len(LAP_COLORS)], transform=pc,
                   zorder=4, linewidths=0, label=f"lap {k + 1}")

    # forecast from the newest routine run
    if not a.no_forecast:
        fc = con.execute("SELECT id FROM forecast WHERE purpose!='gap' ORDER BY made_utc DESC, id DESC LIMIT 1").fetchone()
        if fc:
            pts = con.execute("SELECT lat, lon FROM forecast_point WHERE forecast_id=? ORDER BY time_utc",
                              (fc["id"],)).fetchall()
            ax.plot([p["lon"] for p in pts], [p["lat"] for p in pts], transform=geo,
                    color="#111", lw=1.6, ls=(0, (1, 2)), zorder=5)

    def label(lon, lat, text, dx=0, dy=-18):
        x, y = proj.transform_point(lon, lat, pc)
        ax.annotate(text, (x, y), xytext=(dx, dy), textcoords="offset points", ha="center",
                    fontsize=9, fontfamily="serif", zorder=7,
                    bbox=dict(boxstyle="round,pad=0.15", fc=LAND, ec="none", alpha=0.75))

    ax.plot(b["launch_lon"], b["launch_lat"], "o", ms=6, color="#d63a3a", transform=pc, zorder=6)
    label(b["launch_lon"], b["launch_lat"], "Launch\n" + launch_day(b))
    last = fixes[-1]
    ax.plot(last["lon"], last["lat"], "*", ms=15, color="#f6c02c", mec="#222", mew=0.8,
            transform=pc, zorder=8)
    label(last["lon"], last["lat"], "Last heard\n" + fmt(last["slot_utc"], tz), dy=12)

    now = datetime.now(tz)
    fig.text(0.04, 0.965, f"{b['name']}, {b['callsign']}: the flight so far",
             fontsize=15, fontweight="bold", fontfamily="serif")
    fig.text(0.04, 0.945, f"{now:%A, %B %d, %Y, %I:%M %p %Z} · day {daynum(b, now)}",
             fontsize=9.5, fontfamily="serif", color="#444")
    h, l = ax.get_legend_handles_labels()
    leg = fig.legend(h, l, loc="lower left", bbox_to_anchor=(0.04, 0.025), ncol=len(l),
                     frameon=False, fontsize=9, markerscale=1.8, handletextpad=0.2)
    fig.text(0.96, 0.04, "dashed = asleep overnight   dotted = forecast", ha="right",
             fontsize=9, fontfamily="serif")

    out = a.out or f"{b['name'].lower()}_{now:%Y-%m-%d_%H%M}_polar.png"
    fig.savefig(out, facecolor=fig.get_facecolor())
    print("wrote", out)


def fmt(utc, tz, date_only=False):
    t = datetime.fromisoformat(utc).replace(tzinfo=timezone.utc).astimezone(tz)
    s = f"{t:%a} {t.month}/{t.day}"
    return s if date_only else s + f" {t:%I:%M %p}".replace(" 0", " ")


def launch_day(b):
    d = datetime.fromisoformat(b["flight_start_utc"]).date()   # launch date as entered
    return f"{d:%a} {d.month}/{d.day}"


def daynum(b, now):
    return (now.date() - datetime.fromisoformat(b["flight_start_utc"]).date()).days


if __name__ == "__main__":
    main()
