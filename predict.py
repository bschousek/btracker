"""Predict a floating balloon's trajectory from GFS winds (via Open-Meteo).

Example:
    python predict.py --time "2026-12-10 16:22" --grid HO31 --alt 11000
    python predict.py --time "2026-12-10 16:22" --lat 51.5 --lon -33 --pressure 200
    python predict.py --latest --alt 11000 --float density

The balloon is carried by the wind on one surface:
  --float pressure  constant pressure (default; what HYSPLIT calls isobaric)
  --float density   constant air density, the better model for a superpressure
                    pico balloon.  Needs temperature at a few more levels, so
                    each grid point costs about twice as many API calls.
--latest starts from the balloon's newest transmission in pico.db (spots.py).

Winds come from Open-Meteo's GFS API on a 1-degree grid, only for the grid
points the path reaches, so a run typically downloads a few MB.  The run goes
as far as the data allows: about 16 days past today.  Open-Meteo serves past
days too (stitched short-range GFS forecasts), so a fix from a few days ago is
fine.  Open-Meteo's free API is for non-commercial use.

Downloaded winds are cached (gzipped) in ./met_om/<GFS run>/, so re-runs are
nearly free until GFS updates (every 6 h).  Only the newest KEEP_CYCLES cycles
are kept; older ones are deleted at the start of a run.  Open-Meteo's free
tier allows about 5000 calls an hour and 10000 a day, and each grid point
counts as ~1.3 calls (~2.5 with --float density); a full 1-degree run uses
about 1000-1800 (2000-3500), so expect 2-3 new runs an hour (1-2).
Each run is saved in pico.db (forecast, forecast_point) and exported to
./runs/<name>/: track.csv, track.kml (Google Earth) and run.json.
"""
import argparse
import gzip
import json
import math
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.open-meteo.com/v1/gfs"
META = "https://api.open-meteo.com/data/ncep_gfs025/static/meta.json"
LEVELS = [1000, 975, 950, 925, 900, 850, 800, 700, 600, 500, 400, 300, 250,
          200, 150, 100, 70, 50, 40, 30, 20, 15, 10]       # hPa
FORECAST_DAYS = 16
R_EARTH = 6371000.0
R_DRY = 287.05            # J/(kg K), gas constant of dry air
DENSITY_BAND = 1.35       # density mode fetches levels within p0/1.35..p0*1.35
KEEP_CYCLES = 2           # GFS cycles kept in ./met_om
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "met_om")


# ---------------------------------------------------------------- location

def maidenhead_center(grid):
    """Center (lat, lon) of a 4- or 6-character Maidenhead locator."""
    g = grid.strip().upper()
    if len(g) not in (4, 6):
        raise ValueError("grid must be 4 or 6 characters, e.g. HO31 or HO31ab")
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) == 4:
        return lat + 0.5, lon + 1.0
    lon += (ord(g[4]) - 65) * (2 / 24)
    lat += (ord(g[5]) - 65) * (1 / 24)
    return lat + 0.5 / 24, lon + 1 / 24


def wrap_lon(lon):
    return (lon + 180.0) % 360.0 - 180.0


# -------------------------------------------------------------- Open-Meteo

class WeatherError(Exception):
    """Open-Meteo refused or failed; data fetched so far is cached."""


class RateLimited(WeatherError):
    """Open-Meteo's hourly or daily limit: try again later."""


class OpenMeteo:
    """Hourly GFS series for whole UTC days from ``start`` to ``end``.

    Only the days a run needs are fetched, so an old overnight gap costs a
    day or two of data, not everything from then until now."""

    def __init__(self, start, end=None):
        today = datetime.now(timezone.utc).date()
        if (today - start.date()).days > 92:
            raise WeatherError("Open-Meteo past data only reaches back "
                               "92 days.")
        last = today + timedelta(days=FORECAST_DAYS - 1)
        self.d0 = start.date()
        self.d1 = min(end.date(), last) if end else last
        if self.d1 < self.d0:
            self.d1 = self.d0
        self.t0 = datetime(self.d0.year, self.d0.month, self.d0.day,
                           tzinfo=timezone.utc)
        self.bytes = 0
        self.calls = 0
        self.run = self._model_run()

    @staticmethod
    def _model_run():
        """Start time of the GFS run Open-Meteo is serving (for the cache)."""
        try:
            with urllib.request.urlopen(META, timeout=20) as r:
                t = json.load(r)["last_run_initialisation_time"]
            return datetime.fromtimestamp(t, timezone.utc)
        except Exception:
            now = datetime.now(timezone.utc)
            return now.replace(hour=now.hour // 6 * 6, minute=0, second=0,
                               microsecond=0)

    def get(self, lats, lons, variables):
        """One request for several points; returns a list of 'hourly' dicts."""
        q = urllib.parse.urlencode({
            "latitude": ",".join("%.2f" % x for x in lats),
            "longitude": ",".join("%.2f" % x for x in lons),
            "hourly": ",".join(variables),
            "wind_speed_unit": "ms",
            "timezone": "GMT",
            "start_date": self.d0.isoformat(),
            "end_date": self.d1.isoformat(),
        })
        req = urllib.request.Request(API + "?" + q,
                                     headers={"Accept-Encoding": "gzip"})
        for attempt in range(6):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    raw = r.read()
                    gz = r.headers.get("Content-Encoding") == "gzip"
                break
            except urllib.error.HTTPError as e:
                body = e.read()
                if e.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                body = body[:300].decode("utf-8", "replace")
                if e.code == 429 and "inute" not in body:
                    # Hourly or daily limit: retrying now won't help.
                    raise RateLimited("Open-Meteo rate limit: %s\nData "
                                      "fetched so far is cached; re-run "
                                      "later to continue." % body)
                if e.code == 429:
                    print("  per-minute limit hit; waiting 60 s")
                    time.sleep(60)
                    continue
                if e.code < 500:
                    raise WeatherError("Open-Meteo error %d: %s"
                                       % (e.code, body))
                err = e
            except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
                err = e
            wait = 2 ** attempt
            print("  network error (%s); retrying in %d s" % (err, wait))
            time.sleep(wait)
        else:
            raise WeatherError("Open-Meteo unreachable: %s" % err)
        self.bytes += len(raw)
        self.calls += 1
        data = json.loads(gzip.decompress(raw) if gz else raw)
        if isinstance(data, dict):
            data = [data]
        return [d["hourly"] for d in data]


def prune_cache(keep_run):
    """Delete all but the newest KEEP_CYCLES GFS cycles from ./met_om."""
    if not os.path.isdir(CACHE):
        return
    current = keep_run.strftime("%Y%m%d%H")
    cycles = sorted({d for d in os.listdir(CACHE)
                     if re.fullmatch(r"\d{10}", d)
                     and os.path.isdir(os.path.join(CACHE, d))} | {current})
    keep = set(cycles[-KEEP_CYCLES:]) | {current}
    for d in cycles:
        if d not in keep:
            shutil.rmtree(os.path.join(CACHE, d), ignore_errors=True)
            print("Removed old wind cache met_om/%s" % d)


def float_level(om, lat, lon, launch, alt=None, pressure=None):
    """(pressure hPa, density kg/m3, height m) of the float level at the start.

    Give ``alt`` (m, converted to the pressure with that GFS height) or
    ``pressure`` (hPa)."""
    h = om.get([lat], [lon],
               ["geopotential_height_%dhPa" % p for p in LEVELS] +
               ["temperature_%dhPa" % p for p in LEVELS])[0]
    k = int((launch - om.t0).total_seconds() // 3600)
    col = [(p, h["geopotential_height_%dhPa" % p][k],
            h["temperature_%dhPa" % p][k]) for p in LEVELS]
    col = [c for c in col if None not in c]
    for (p1, z1, t1), (p2, z2, t2) in zip(col, col[1:]):
        if alt is not None:
            if not z1 <= alt <= z2:
                continue
            f = (alt - z1) / (z2 - z1)
        else:
            if not p1 >= pressure >= p2:
                continue
            f = (math.log(p1) - math.log(pressure)) / (math.log(p1)
                                                         - math.log(p2))
        p = math.exp(math.log(p1) + f * (math.log(p2) - math.log(p1)))
        t = t1 + f * (t2 - t1) + 273.15
        return p, p * 100.0 / (R_DRY * t), z1 + f * (z2 - z1)
    raise WeatherError("Float level is outside the GFS levels at the "
                       "start point")


def latest_fix(con, b):
    """(time, lat, lon, alt or None, grid, tx id) of the balloon's newest
    usable transmission in pico.db."""
    rows = con.execute(
        "SELECT * FROM transmission WHERE balloon_id = ? AND pos_flag IS NULL "
        "ORDER BY slot_utc DESC LIMIT 1", (b["id"],)).fetchall()
    if not rows:
        sys.exit("No transmissions for %s yet: run spots.py first."
                 % b["name"])
    r = rows[0]
    t = parse_utc(r["slot_utc"])
    return (t, r["lat"], r["lon"], recent_alt(con, b, t), r["grid"],
            r["id"])


def recent_alt(con, b, t, hours=3):
    """Median altitude of good main messages in the ``hours`` up to ``t``
    (type 3 messages carry none, and a stray decode can read 0 m)."""
    lo = (t - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")
    alts = sorted(r[0] for r in con.execute(
        "SELECT alt_m FROM transmission WHERE balloon_id = ? AND slot_utc "
        "BETWEEN ? AND ? AND alt_m IS NOT NULL AND alt_flag IS NULL",
        (b["id"], lo, t.strftime("%Y-%m-%d %H:%M"))))
    return alts[len(alts) // 2] if alts else None


def parse_utc(text):
    return datetime.strptime(text[:16], "%Y-%m-%d %H:%M").replace(
        tzinfo=timezone.utc)


class WindField:
    """Winds on the float surface on a lat/lon lattice, fetched on demand.

    The surface is constant pressure (``density`` None) or constant air
    density, starting at ``pressure``.  Each node holds an hourly series of
    (u, v, height) on that surface."""

    def __init__(self, om, pressure, step, density=None):
        self.om = om
        self.step = step
        self.density = density
        self.clamped = 0          # density mode: hours outside the levels
        if density is None:
            lo = max(p for p in LEVELS if p <= pressure)       # higher up
            hi = min(p for p in LEVELS if p >= pressure)       # lower down
            self.levels = sorted({hi, lo}, reverse=True)
            self.w = (0.0 if hi == lo else
                      (math.log(pressure) - math.log(hi))
                      / (math.log(lo) - math.log(hi)))
            names = ["wind_speed", "wind_direction", "geopotential_height"]
            tag = "p%d-%d" % (lo, hi)
        else:
            # The density surface moves up and down with temperature, so
            # take every level that might hold it, plus one either side.
            top = pressure / DENSITY_BAND
            bot = pressure * DENSITY_BAND
            lo = max([p for p in LEVELS if p <= top] or [LEVELS[-1]])
            hi = min([p for p in LEVELS if p >= bot] or [LEVELS[0]])
            self.levels = [p for p in LEVELS if lo <= p <= hi]
            names = ["wind_speed", "wind_direction", "geopotential_height",
                     "temperature"]
            tag = "rho%d-%d" % (lo, hi)
        self.vars = ["%s_%dhPa" % (n, p) for p in self.levels for n in names]
        self.nodes = {}
        self.cache_dir = os.path.join(
            CACHE, om.run.strftime("%Y%m%d%H"),
            "%s_s%g_%s_%s" % (tag, step, om.d0.strftime("%Y%m%d"),
                              om.d1.strftime("%Y%m%d")))
        os.makedirs(self.cache_dir, exist_ok=True)

    def _cache(self, key):
        return os.path.join(self.cache_dir, "%d_%d.json.gz" % key)

    def _load(self, keys):
        """Make sure every lattice node in ``keys`` is in memory."""
        need = []
        for key in keys:
            if key in self.nodes:
                continue
            path = self._cache(key)
            if os.path.exists(path):
                with gzip.open(path, "rt") as fh:
                    self.nodes[key] = self._convert(json.load(fh))
            else:
                need.append(key)
        if not need:
            return
        lats = [k[0] * self.step for k in need]
        lons = [wrap_lon(k[1] * self.step) for k in need]
        for key, h in zip(need, self.om.get(lats, lons, self.vars)):
            with gzip.open(self._cache(key), "wt") as fh:
                json.dump(h, fh, separators=(",", ":"))
            self.nodes[key] = self._convert(h)

    def _uvz(self, h, p):
        """Hourly (u, v, height) at level ``p``; speed/direction (from)."""
        out = []
        for si, di, zi in zip(h["wind_speed_%dhPa" % p],
                              h["wind_direction_%dhPa" % p],
                              h["geopotential_height_%dhPa" % p]):
            if None in (si, di, zi):
                out.append(None)
            else:
                r = math.radians(di)
                out.append((-si * math.sin(r), -si * math.cos(r), zi))
        return out

    def _convert(self, h):
        if self.density is None:
            # Interpolate in ln p between the two levels.
            a = self._uvz(h, self.levels[0])        # lower (higher p)
            b = self._uvz(h, self.levels[-1])
            w = self.w
            return [None if x is None or y is None else
                    tuple(xa + w * (ya - xa) for xa, ya in zip(x, y))
                    for x, y in zip(a, b)]
        # Density mode: each hour, find where the column's density
        # (p / R T, falling with height) equals the target; interpolate in
        # ln(density).  Outside the fetched levels, use the nearest level.
        uvz = [self._uvz(h, p) for p in self.levels]
        temps = [h["temperature_%dhPa" % p] for p in self.levels]
        ln_target = math.log(self.density)
        out = []
        for i in range(len(uvz[0])):
            col = []
            for j, p in enumerate(self.levels):
                if uvz[j][i] is None or temps[j][i] is None:
                    break
                rho = p * 100.0 / (R_DRY * (temps[j][i] + 273.15))
                col.append((math.log(rho), uvz[j][i]))
            if len(col) < len(self.levels):
                out.append(None)
                continue
            if ln_target >= col[0][0]:
                out.append(col[0][1])
                self.clamped += 1
                continue
            if ln_target <= col[-1][0]:
                out.append(col[-1][1])
                self.clamped += 1
                continue
            for (r1, x), (r2, y) in zip(col, col[1:]):
                if r1 >= ln_target >= r2:
                    f = (r1 - ln_target) / (r1 - r2)
                    out.append(tuple(a + f * (b - a) for a, b in zip(x, y)))
                    break
        return out

    def at(self, t, lat, lon):
        """(u, v, height) at time ``t`` and position, or None past the data."""
        s = self.step
        i0, j0 = math.floor(lat / s), math.floor(lon / s)
        fy, fx = lat / s - i0, lon / s - j0
        n = round(360 / s)
        corners = [(i0, j0 % n), (i0, (j0 + 1) % n),
                   (i0 + 1, j0 % n), (i0 + 1, (j0 + 1) % n)]
        self._load(corners)
        hrs = (t - self.om.t0).total_seconds() / 3600.0
        k = math.floor(hrs)
        ft = hrs - k
        weights = [(1 - fy) * (1 - fx), (1 - fy) * fx, fy * (1 - fx), fy * fx]
        out = [0.0, 0.0, 0.0]
        for key, wgt in zip(corners, weights):
            series = self.nodes[key]
            if k < 0 or k + 1 >= len(series):
                return None
            a, b = series[k], series[k + 1]
            if a is None or b is None:
                return None
            for c in range(3):
                out[c] += wgt * (a[c] + ft * (b[c] - a[c]))
        return out


# --------------------------------------------------------------- integrate

def move(lat, lon, u, v, dt):
    lat2 = lat + math.degrees(v * dt / R_EARTH)
    lon2 = lon + math.degrees(
        u * dt / (R_EARTH * max(math.cos(math.radians(lat)), 1e-6)))
    return max(-89.9, min(89.9, lat2)), wrap_lon(lon2)


def trajectory(field, launch, lat, lon, max_hours, dt_min=10):
    """Midpoint (RK2) integration; returns positions on each whole UTC hour
    (time, lat, lon, height), starting with the launch point."""
    dt_max = dt_min * 60.0
    t = launch
    end = launch + timedelta(hours=max_hours)
    first = field.at(t, lat, lon)
    if first is None:
        raise WeatherError("No wind data at the start time/place.")
    pts = [(t, lat, lon, first[2])]
    next_out = launch.replace(minute=0, second=0, microsecond=0)         + timedelta(hours=1)
    while t < end:
        # Shorten the step so it lands exactly on the next whole hour.
        dt = min(dt_max, (next_out - t).total_seconds())
        w1 = field.at(t, lat, lon)
        if w1 is None:
            break
        mlat, mlon = move(lat, lon, w1[0], w1[1], dt / 2)
        w2 = field.at(t + timedelta(seconds=dt / 2), mlat, mlon)
        if w2 is None:
            break
        lat, lon = move(lat, lon, w2[0], w2[1], dt)
        t += timedelta(seconds=dt)
        if t >= next_out:
            here = field.at(t, lat, lon)
            pts.append((t, lat, lon, here[2] if here else pts[-1][3]))
            next_out += timedelta(hours=1)
    return pts


# ------------------------------------------------------------------ output

def write_outputs(rundir, pts, name):
    with open(os.path.join(rundir, "track.csv"), "w") as fh:
        fh.write("utc,lat,lon,height_m\n")
        for t, la, lo, h in pts:
            fh.write("%s,%.3f,%.3f,%.0f\n"
                     % (t.strftime("%Y-%m-%d %H:%M"), la, lo, h))

    # Google Earth: the path plus a pin each day near 00 UTC.  Split the line
    # where it crosses the date line so it isn't drawn across the globe.
    segs, cur = [], []
    for i, (_, la, lo, h) in enumerate(pts):
        if cur and abs(lo - pts[i - 1][2]) > 180:
            segs.append(cur)
            cur = []
        cur.append("%.4f,%.4f,%.0f" % (lo, la, h))
    segs.append(cur)
    lines = "".join(
        "<Placemark><styleUrl>#t</styleUrl><LineString><tessellate>1"
        "</tessellate><altitudeMode>absolute</altitudeMode><coordinates>%s"
        "</coordinates></LineString></Placemark>\n" % " ".join(s)
        for s in segs if len(s) > 1)
    pins = "".join(
        "<Placemark><name>%s</name><Point><coordinates>%.4f,%.4f"
        "</coordinates></Point></Placemark>\n"
        % (t.strftime("%b %d %H:%MZ"), lo, la)
        for t, la, lo, _ in pts if t.hour == 0)
    with open(os.path.join(rundir, "track.kml"), "w") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                 '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
                 '<name>%s</name>\n<Style id="t"><LineStyle>'
                 '<color>ff00a5ff</color><width>3</width></LineStyle>'
                 '</Style>\n%s%s</Document></kml>\n' % (name, lines, pins))


# -------------------------------------------------------------------- main

def run_forecast(launch, lat, lon, alt=None, pressure=None,
                 mode="pressure", density=None, hours=None, step=1.0,
                 quiet=False):
    """Run one trajectory.  Returns (meta, pts, stats): ``meta`` holds the
    forecast table's settings columns, ``pts`` the hourly track.

    Raises WeatherError (RateLimited for quota) if the data can't be had."""
    say = (lambda *a: None) if quiet else print
    if alt is None and pressure is None:
        alt = 11000.0
    if density:
        mode = "density"
    end = launch + timedelta(hours=hours) if hours else None
    om = OpenMeteo(launch, end)
    prune_cache(om.run)
    if pressure and not LEVELS[-1] <= pressure <= LEVELS[0]:
        raise WeatherError("Pressure must be between %d and %d hPa"
                           % (LEVELS[-1], LEVELS[0]))
    p, rho, z = float_level(om, lat, lon, launch,
                            None if pressure else alt, pressure)
    if density:
        rho = density
    say("Float: %s, %.0f hPa / %.4f kg/m3 / %.0f m at the start"
        % ("constant density" if mode == "density" else "constant pressure",
           p, rho, z))
    say("Weather: GFS %s run via Open-Meteo, %s to %s"
        % (om.run.strftime("%Y-%m-%d %Hz"), om.d0, om.d1))
    field = WindField(om, p, step, rho if mode == "density" else None)
    pts = trajectory(field, launch, lat, lon, hours or 24 * 120)
    meta = {"start_utc": launch.strftime("%Y-%m-%d %H:%M"),
            "start_lat": round(lat, 4), "start_lon": round(lon, 4),
            "model": "gfs/open-meteo",
            "gfs_cycle": om.run.strftime("%Y-%m-%d %Hz"),
            "float_mode": mode, "pressure_hpa": round(p, 1),
            "density_kgm3": round(rho, 5), "alt_m": round(z),
            "step_deg": step}
    stats = {"mb": om.bytes / 1e6, "requests": om.calls,
             "points": len(field.nodes), "clamped": field.clamped}
    return meta, pts, stats


def main():
    import db
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--time",
                    help='time of the fix in UTC, "YYYY-MM-DD HH:MM"')
    ap.add_argument("--lat", type=float, help="decimal degrees, N positive")
    ap.add_argument("--lon", type=float, help="decimal degrees, E positive")
    ap.add_argument("--grid", help="Maidenhead locator instead of lat/lon")
    ap.add_argument("--latest", action="store_true",
                    help="start from the balloon's newest transmission in "
                         "pico.db (time, place, recent altitude)")
    ap.add_argument("--balloon", help="balloon name or callsign (default: "
                                      "the one in flight)")
    ap.add_argument("--alt", type=float,
                    help="float altitude in m (default 11000)")
    ap.add_argument("--pressure", type=float,
                    help="float pressure in hPa (overrides --alt)")
    ap.add_argument("--float", choices=["pressure", "density"],
                    default="pressure",
                    help="surface the balloon follows (default pressure)")
    ap.add_argument("--density", type=float,
                    help="float density in kg/m3 (implies --float density; "
                         "default: the air density at the start)")
    ap.add_argument("--hours", type=float,
                    help="run length; default is as long as the data allows")
    ap.add_argument("--step", type=float, default=1.0,
                    help="wind grid spacing in degrees (default 1.0; 0.5 "
                         "is finer but downloads ~4x more)")
    ap.add_argument("--name", help="run folder name (default from time, "
                                   "plus _rho for density mode)")
    ap.add_argument("--no-save", action="store_true",
                    help="don't record the run in pico.db")
    a = ap.parse_args()

    con = db.connect()
    b = None
    if a.latest or a.balloon:
        b = (db.balloon(con, a.balloon) if a.balloon
             else db.default_balloon(con))
    alt, grid, tx_id = a.alt, a.grid, None
    if a.latest:
        launch, lat, lon, fix_alt, grid, tx_id = latest_fix(con, b)
        if alt is None and not a.pressure:
            alt = fix_alt
            if alt is None:
                print("No recent altitude in pico.db; assuming 11000 m")
    else:
        if not a.time:
            sys.exit("Give --time, or --latest")
        if a.grid:
            lat, lon = maidenhead_center(a.grid)
        elif a.lat is not None and a.lon is not None:
            lat, lon = a.lat, wrap_lon(a.lon)
        else:
            sys.exit("Give --lat and --lon, or --grid")
        launch = parse_utc(a.time)
    mode = "density" if a.density else a.float
    print("Start: %s UTC at %.3f, %.3f%s"
          % (launch.strftime("%Y-%m-%d %H:%M"), lat, lon,
             " (%s)" % grid if grid else ""))
    try:
        meta, pts, st = run_forecast(launch, lat, lon, alt, a.pressure, mode,
                                     a.density, a.hours, a.step)
    except WeatherError as e:
        sys.exit(str(e))

    if a.name:
        name = a.name
    else:  # start time, float mode and GFS cycle; never reuse a folder
        cyc = re.sub(r"\D", "", meta.get("gfs_cycle") or "")
        base = (launch.strftime("%Y%m%d_%H%M")
                + ("_rho" if mode == "density" else "")
                + ("_gfs" + cyc if cyc else ""))
        name, n = base, 2
        while os.path.exists(os.path.join(HERE, "runs", name)):
            name, n = "%s_%d" % (base, n), n + 1
    rundir = os.path.join(HERE, "runs", name)
    os.makedirs(rundir, exist_ok=True)
    write_outputs(rundir, pts, name)
    with open(os.path.join(rundir, "run.json"), "w") as fh:
        json.dump(dict(meta, grid=grid, made_utc=db.now_utc()), fh, indent=1)
    if not a.no_save:
        meta.update(balloon_id=b["id"] if b else None, purpose="routine",
                    start_grid=grid, start_tx_id=tx_id,
                    folder="runs/" + name)
        fid = db.save_forecast(con, meta, pts)
        con.commit()
        print("Saved as forecast %d in pico.db" % fid)

    end = pts[-1]
    hours = (end[0] - launch).total_seconds() / 3600
    print("Downloaded %.1f MB in %d requests (%d grid points)"
          % (st["mb"], st["requests"], st["points"]))
    if st["clamped"]:
        print("Note: %d node-hours had the float density outside the "
              "fetched levels (nearest level used)" % st["clamped"])
    print("Done: %.0f h, ends %s UTC at %.2f, %.2f, %.0f m"
          % (hours, end[0].strftime("%Y-%m-%d %H:%M"), end[1], end[2],
             end[3]))
    print("Daily positions (00 UTC):")
    for t, la, lo, h in pts:
        if t.hour == 0:
            print("  %s  %7.2f %8.2f  %6.0f m"
                  % (t.strftime("%b %d %H:%MZ"), la, lo, h))
    print("Files in", rundir)


if __name__ == "__main__":
    main()
