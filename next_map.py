"""'Where the model takes her next' map, from pico.db.

  python next_map.py [--balloon Bernie] [--forecast ID] [--out file.png]

Track colours by sun height at the balloon: asleep (dotted blue), sun between
5 deg and wake (orange, just short), awake (green). Each awake window's peak is marked.
"""
import argparse
import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from matplotlib.lines import Line2D

import db
from gaps import interp

LAND, OCEAN, EDGE = "#f3ecdc", "#e3e9ea", "#8a8473"
ASLEEP, SHORT, AWAKE, HEARD = "#2f7fd8", "#d99a0b", "#15803d", "#4a4a4a"
SERIF = "serif"


def utc(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def sun_elev(t, lat, lon):
    """Solar elevation in degrees (NOAA approximation, good to ~0.5 deg)."""
    d = (t - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)).total_seconds() / 86400
    g = math.radians((357.529 + 0.98560028 * d) % 360)
    q = (280.459 + 0.98564736 * d) % 360
    L = math.radians(q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    e = math.radians(23.439 - 0.00000036 * d)
    dec = math.asin(math.sin(e) * math.sin(L))
    ra = math.degrees(math.atan2(math.cos(e) * math.sin(L), math.cos(L))) % 360
    gmst = (280.46061837 + 360.98564736629 * d) % 360
    ha = math.radians((gmst + lon - ra + 540) % 360 - 180)
    la = math.radians(lat)
    return math.degrees(math.asin(math.sin(la) * math.sin(dec) +
                                  math.cos(la) * math.cos(dec) * math.cos(ha)))


def state(el, wake):
    return "awake" if el >= wake else "short" if el >= 5 else "asleep"


def fine_track(pts, minutes=10):
    """Interpolate the hourly forecast to finer steps for colouring."""
    t0, t1 = utc(pts[0]["time_utc"]), utc(pts[-1]["time_utc"])
    rows = [(utc(p["time_utc"]), p["lat"], p["lon"], None) for p in pts]
    out, t = [], t0
    while t <= t1:
        lat, lon, _ = interp(rows, t)
        out.append((t, lat, lon))
        t += timedelta(minutes=minutes)
    return out


COMPARE = ["#9d4edd", "#c2410c", "#0e7490"]


def unwrap_lons(lons):
    """Keep a track that crosses 180 in one continuous range."""
    if max(lons) - min(lons) > 180:
        return [lo + 360 if lo < 0 else lo for lo in lons]
    return lons


def hm(t):
    return f"{t:%I:%M %p}".lstrip("0")


def md(t):
    return f"{t:%a} {t.month}/{t.day}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--balloon")
    ap.add_argument("--forecast", type=int, nargs="+",
                    help="forecast id(s); the first is drawn in full, the rest as "
                         "comparison lines (default: the newest)")
    ap.add_argument("--compare", type=int, default=0, metavar="N",
                    help="also draw the N previous non-gap forecasts")
    ap.add_argument("--days", type=float, default=5,
                    help="days of forecast to show (default 5)")
    ap.add_argument("--out")
    a = ap.parse_args()

    con = db.connect()
    b = db.balloon(con, a.balloon) if a.balloon else db.default_balloon(con)
    tz = ZoneInfo(b["display_tz"] or "UTC")
    wake = b["wake_sun_deg"] or 7
    ids = a.forecast or [r["id"] for r in con.execute(
        "SELECT id FROM forecast WHERE balloon_id=? AND purpose!='gap' "
        "ORDER BY made_utc DESC, id DESC LIMIT ?", (b["id"], 1 + a.compare))]
    fcs = [con.execute("SELECT * FROM forecast WHERE id=?", (i,)).fetchone() for i in ids]
    if not all(fcs):
        raise SystemExit("No such forecast: %s" % ids)
    fc = fcs[0]

    def track(f):
        end = (utc(f["start_utc"]) + timedelta(days=a.days)).strftime("%Y-%m-%d %H:%M")
        pts = con.execute("SELECT time_utc, lat, lon FROM forecast_point WHERE forecast_id=? "
                          "AND time_utc<=? ORDER BY time_utc", (f["id"], end)).fetchall()
        return fine_track(pts)

    trk = track(fc)
    others = [(f, track(f)) for f in fcs[1:]]
    els = [sun_elev(t, la, lo) for t, la, lo in trk]
    sts = [state(e, wake) for e in els]

    # heard positions, last 3 days before the forecast start
    t_start = utc(fc["start_utc"])
    heard = con.execute(
        "SELECT slot_utc, lat, lon FROM transmission WHERE balloon_id=? AND pos_flag IS NULL "
        "AND slot_utc>=? AND slot_utc<=? ORDER BY slot_utc",
        (b["id"], (t_start - timedelta(days=3)).strftime("%Y-%m-%d %H:%M"), fc["start_utc"])).fetchall()

    allp = trk + [p for _, t in others for p in t]
    lats = [p[1] for p in allp] + [h["lat"] for h in heard]
    lons = unwrap_lons([p[2] for p in allp] + [h["lon"] for h in heard])
    lo0, lo1 = min(lons) - 8, max(lons) + 8
    la0, la1 = max(-80, min(lats) - 8), min(85, max(lats) + 8)
    proj = ccrs.LambertConformal(central_longitude=(lo0 + lo1) / 2,
                                 central_latitude=(la0 + la1) / 2,
                                 standard_parallels=(la0 + 5, la1 - 5))
    pc, geo = ccrs.PlateCarree(), ccrs.Geodetic()

    fig = plt.figure(figsize=(12, 7), dpi=150, facecolor="#faf6ee")
    ax = fig.add_axes([0.04, 0.11, 0.92, 0.76], projection=proj)
    ax.set_extent([lo0, lo1, la0, la1], crs=pc)
    ax.add_feature(cfeature.OCEAN.with_scale("50m"), facecolor=OCEAN)
    ax.add_feature(cfeature.LAND.with_scale("50m"), facecolor=LAND, edgecolor="none")
    ax.add_feature(cfeature.COASTLINE.with_scale("50m"), edgecolor=EDGE, linewidth=0.4)
    ax.add_feature(cfeature.BORDERS.with_scale("50m"), edgecolor=EDGE, linewidth=0.4)
    ax.gridlines(xlocs=range(-180, 181, 10), ylocs=range(-80, 81, 10),
                 color="#b8bcb8", linewidth=0.4, alpha=0.7)

    # heard
    if heard:
        ax.plot([h["lon"] for h in heard], [h["lat"] for h in heard], transform=geo,
                color=HEARD, lw=1.2, ls=(0, (4, 2)), marker="o", ms=3, zorder=4)

    # comparison forecasts: thin dashed lines, end marked
    cmp_hand = []
    for n, (f, t) in enumerate(others):
        col = COMPARE[n % len(COMPARE)]
        ax.plot([p[2] for p in t], [p[1] for p in t], transform=geo, color=col, lw=1.6,
                ls=(0, (5, 2.5)), zorder=4.5)
        ax.plot(t[-1][2], t[-1][1], "D", ms=6, mfc="white", mec=col, mew=1.4, transform=pc,
                zorder=6)
        for k in range(144, len(t), 144):          # a tick each day, labelled with the date
            lt = t[k][0].astimezone(tz)
            ax.plot(t[k][2], t[k][1], "o", ms=4, color=col, transform=pc, zorder=6)
            px, py = proj.transform_point(t[k][2], t[k][1], pc)
            ax.annotate(f"{lt.month}/{lt.day}", (px, py), xytext=(0, -11),
                        textcoords="offset points", ha="center", fontsize=7.5,
                        color=col, fontfamily=SERIF, zorder=6)
        cmp_hand.append((Line2D([], [], color=col, lw=1.6, ls=(0, (5, 2.5))),
                         f"earlier: GFS {f['gfs_cycle'] or '?'} (#{f['id']})"))

    # forecast, in runs of the same state
    style = {"asleep": dict(color=ASLEEP, lw=1.8, ls=(0, (1, 1.6))),
             "short": dict(color=SHORT, lw=3.5, solid_capstyle="round"),
             "awake": dict(color=AWAKE, lw=3.5, solid_capstyle="round")}
    i = 0
    while i < len(trk) - 1:
        j = i
        while j + 1 < len(trk) and sts[j + 1] == sts[i]:
            j += 1
        seg = trk[i:j + 2]
        ax.plot([p[2] for p in seg], [p[1] for p in seg], transform=geo, zorder=5,
                **style[sts[i]])
        i = j + 1

    # direction arrows every 12 h while asleep
    for k in range(36, len(trk) - 6, 72):
        (_, y0, x0), (_, y1, x1) = trk[k], trk[k + 3]
        p0, p1 = proj.transform_point(x0, y0, pc), proj.transform_point(x1, y1, pc)
        ax.annotate("", p1, p0, arrowprops=dict(arrowstyle="-|>", color="#111",
                    mutation_scale=13, lw=0), zorder=6)

    renderer = fig.canvas.get_renderer()
    placed = []          # display-space boxes of labels and markers already drawn

    def overlaps(bb):
        return any(bb.overlaps(o) for o in placed)

    def label(x, y, text, dx, dy):
        """Label a point, trying offsets around it until nothing overlaps."""
        px, py = proj.transform_point(x, y, pc)
        first, *rest = text.split("\n")
        cands = [(dx, dy), (0, 30), (0, -45), (85, -5), (-85, -5), (85, 30), (-85, 30),
                 (85, -45), (-85, -45), (0, 60), (0, -75), (130, 10), (-130, 10)]
        for cx, cy in cands:
            arts = [ax.annotate(first, (px, py), xytext=(cx, cy), textcoords="offset points",
                                ha="center", va="bottom", fontsize=9.5, fontweight="bold",
                                fontfamily=SERIF, zorder=9,
                                arrowprops=dict(arrowstyle="-", color="#222", lw=0.8,
                                                shrinkA=0, shrinkB=5))]
            if rest:
                arts.append(ax.annotate("\n".join(rest), (px, py), xytext=(cx, cy),
                                        textcoords="offset points", ha="center", va="top",
                                        fontsize=9, fontfamily=SERIF, zorder=9))
            boxes = [a.get_window_extent(renderer).expanded(1.05, 1.1) for a in arts]
            if not any(overlaps(bb) for bb in boxes) or (cx, cy) == cands[-1]:
                placed.extend(boxes)
                return
            for a in arts:
                a.remove()

    # peak of each awake window
    i, flip = 0, 1
    while i < len(trk):
        if sts[i] != "awake":
            i += 1
            continue
        j = i
        while j + 1 < len(trk) and sts[j + 1] == "awake":
            j += 1
        if i == 0:          # window already under way at the start: it was heard
            i = j + 1
            continue
        k = max(range(i, j + 1), key=lambda n: els[n])
        t, la, lo = trk[k]
        ax.plot(lo, la, "o", ms=9, color=AWAKE, mec="#111", mew=1, transform=pc, zorder=8)
        lt = t.astimezone(tz)
        label(lo, la, f"{md(lt)} {hm(lt)}\nsun {els[k]:.0f}°", 0, 22 * flip)
        flip = -flip
        i = j + 1

    # start, now, end
    _, sla, slo = trk[0]
    ax.plot(slo, sla, "*", ms=16, color="#f6c02c", mec="#222", mew=0.8, transform=pc, zorder=8)
    label(slo, sla, f"Model starts\n{md(t_start.astimezone(tz))} {hm(t_start.astimezone(tz))}",
          70, -45)
    now = datetime.now(timezone.utc)
    if trk[0][0] < now < trk[-1][0]:
        la, lo, _ = interp([(p[0], p[1], p[2], None) for p in trk], now)
        ax.plot(lo, la, "o", ms=8, color="#d6336c", mec="#222", transform=pc, zorder=8)
        label(lo, la, f"Probably here now\n{hm(now.astimezone(tz))}", -90, 15)
    t, la, lo = trk[-1]
    ax.plot(lo, la, "D", ms=8, mfc="white", mec="#111", mew=1.4, transform=pc, zorder=8)
    label(lo, la, f"Model ends\n{md(t.astimezone(tz))} {hm(t.astimezone(tz))}", 0, -30)

    # header, legend, source line
    nl = datetime.now(tz)
    fig.text(0.04, 0.955, f"{b['name']}, {b['callsign']}: where the model takes her next",
             fontsize=15, fontweight="bold", fontfamily=SERIF)
    fig.text(0.04, 0.925, f"{nl:%A, %B} {nl.day}, {nl:%Y}, {hm(nl)} {nl:%Z}", fontsize=9.5,
             fontfamily=SERIF, color="#444")
    hand = [Line2D([], [], **style["asleep"]),
            Line2D([], [], color=SHORT, lw=3.5),
            Line2D([], [], color=AWAKE, lw=3.5),
            Line2D([], [], color=HEARD, lw=1.2, marker="o", ms=3)]
    hand += [h for h, _ in cmp_hand]
    labs = [f"GFS {fc['gfs_cycle'] or '?'} (#{fc['id']}):  asleep", f"sun 5–{wake:g}°, just short", f"awake, sun ≥{wake:g}°",
            "heard, last 3 days"] + [l for _, l in cmp_hand]
    fig.legend(hand, labs, loc="lower left", bbox_to_anchor=(0.04, 0.035), ncol=4 if not cmp_hand else 3,
               frameon=False, prop={"family": SERIF, "size": 9.5})
    mode = (f"constant density {fc['density_kgm3']:.3f} kg/m³" if fc["float_mode"] == "density"
            else f"constant pressure {fc['pressure_hpa']:.0f} hPa")
    fig.text(0.04, 0.015, f"Model: forecast {fc['id']}, GFS {fc['gfs_cycle'] or 'cycle unknown'} "
             f"via Open-Meteo, {mode}, {fc['alt_m']:,.0f} m, from {fc['start_grid'] or ''} "
             f"{fc['start_lat']:.1f}, {fc['start_lon']:.1f}. Map: Natural Earth.",
             fontsize=8, fontfamily=SERIF, color="#555")

    out = a.out or f"{b['name'].lower()}_{nl:%Y-%m-%d_%H%M}_next.png"
    fig.savefig(out, facecolor=fig.get_facecolor())
    print("wrote", out)


if __name__ == "__main__":
    main()
