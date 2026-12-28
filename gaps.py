"""Silent periods ("gaps") and the best-estimate path through each one.

Usage:
    python gaps.py              # update gaps for the balloon in flight
    python gaps.py --list       # show the gaps and their newest tracks
    python gaps.py --no-rerun   # find gaps and adjust, but fetch no weather

A gap is any silence longer than GAP_HOURS between usable transmissions,
or since the last one (an open gap).  For each gap:

  raw track       a constant-density forecast from the last fix before the
                  silence, at her recent altitude, through the whole gap.
                  It is re-run whenever a newer GFS cycle could improve the
                  winds for the gap's hours (Open-Meteo replaces forecast
                  hours with near-analysis ones as cycles come in), so the
                  path through a past night keeps getting better until the
                  data settles, about half a day after the gap ends.
  adjusted track  once she is heard again (method a, 'linear-shift'): the
                  raw track's miss at the reappearance is spread back over
                  the gap in proportion to time, so the path leaves the last
                  fix unchanged and lands exactly on the next one.

Every version is kept (gap_track.version); the newest is current.  Each
point has an uncertainty radius: RADIUS_KM + KM_PER_HOUR x hours since the
last fix for a raw track, and x hours to the nearer fix for an adjusted one
(so it is pinned at both ends and widest mid-gap).  These are starting
guesses, to be refitted from score.py's error-versus-lead numbers.
"""
import argparse
import math
import sys
from datetime import datetime, timedelta, timezone

import db
from predict import (OpenMeteo, RateLimited, WeatherError, parse_utc,
                     recent_alt, run_forecast, wrap_lon)

GAP_HOURS = 3.0
OPEN_GAP_LOOKAHEAD_H = 24       # an open gap's track runs this far past now
SETTLE_HOURS = 12               # winds this long past are settled: a track
                                # made this long after a gap ended is final
RADIUS_KM = 50.0
KM_PER_HOUR = 15.0
FMT = "%Y-%m-%d %H:%M"


def km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((la2 - la1) / 2) ** 2 +
         math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(min(1.0, h)))


def interp(pts, t):
    """(lat, lon, h) on a track of (datetime, lat, lon, h) at ``t``."""
    if t <= pts[0][0]:
        return pts[0][1:]
    for (t1, la1, lo1, h1), (t2, la2, lo2, h2) in zip(pts, pts[1:]):
        if t1 <= t <= t2:
            f = (t - t1) / (t2 - t1)
            dlo = (lo2 - lo1 + 180) % 360 - 180
            return (la1 + f * (la2 - la1), wrap_lon(lo1 + f * dlo),
                    None if h1 is None or h2 is None else h1 + f * (h2 - h1))
    return pts[-1][1:]


# ------------------------------------------------------------ find gaps

def find_gaps(con, b, now):
    """Insert new gaps and close open ones; returns the open/changed ids."""
    txs = con.execute(
        "SELECT id, slot_utc FROM transmission WHERE balloon_id = ? AND "
        "pos_flag IS NULL ORDER BY slot_utc", (b["id"],)).fetchall()
    stamp = db.now_utc()
    found = []
    for a, c in zip(txs, txs[1:]):
        if (parse_utc(c["slot_utc"]) - parse_utc(a["slot_utc"])
                > timedelta(hours=GAP_HOURS)):
            found.append((a, c))
    if txs and now - parse_utc(txs[-1]["slot_utc"]) > timedelta(
            hours=GAP_HOURS):
        found.append((txs[-1], None))
    keep = set()
    for a, c in found:
        g = con.execute("SELECT * FROM gap WHERE balloon_id = ? AND "
                        "last_tx_id = ?", (b["id"], a["id"])).fetchone()
        if g is None:
            cur = con.execute(
                "INSERT INTO gap (balloon_id, last_tx_id, next_tx_id, "
                "start_utc, end_utc, created_utc) VALUES (?,?,?,?,?,?)",
                (b["id"], a["id"], c and c["id"], a["slot_utc"],
                 c and c["slot_utc"], stamp))
            keep.add(cur.lastrowid)
        else:
            keep.add(g["id"])
            if (c and c["id"]) != g["next_tx_id"]:
                con.execute("UPDATE gap SET next_tx_id = ?, end_utc = ?, "
                            "updated_utc = ? WHERE id = ?",
                            (c and c["id"], c and c["slot_utc"], stamp,
                             g["id"]))
    # A late spot can fill a gap: drop gaps no longer found.
    for g in con.execute("SELECT id FROM gap WHERE balloon_id = ?",
                         (b["id"],)).fetchall():
        if g["id"] not in keep:
            con.execute("DELETE FROM gap WHERE id = ?", (g["id"],))
    return keep


# ------------------------------------------------------------ tracks

def newest(con, gap_id, kind=None):
    q = "SELECT * FROM gap_track WHERE gap_id = ?"
    args = [gap_id]
    if kind:
        q += " AND kind = ?"
        args.append(kind)
    return con.execute(q + " ORDER BY version DESC LIMIT 1", args).fetchone()


def add_track(con, gap_id, kind, method, forecast_id, miss, points):
    v = con.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM gap_track "
                    "WHERE gap_id = ?", (gap_id,)).fetchone()[0]
    cur = con.execute(
        "INSERT INTO gap_track (gap_id, version, kind, method, forecast_id, "
        "miss_km, made_utc) VALUES (?,?,?,?,?,?,?)",
        (gap_id, v, kind, method, forecast_id,
         None if miss is None else round(miss, 1), db.now_utc()))
    con.executemany(
        "INSERT OR REPLACE INTO gap_point VALUES (?,?,?,?,?,?)",
        [(cur.lastrowid, t.strftime(FMT), round(la, 4), round(lo, 4),
          None if h is None else round(h), round(r)) for t, la, lo, h, r
         in points])
    return v


def _cycle(text):
    return datetime.strptime(text, "%Y-%m-%d %Hz").replace(
        tzinfo=timezone.utc) if text else None


def needs_rerun(raw, gap, now, cycle):
    """True if there's no raw track, or a newer GFS cycle could still change
    it: some of the winds it used over the gap were forecasts, not yet
    settled past weather (Open-Meteo's past hours don't change with newer
    cycles, give or take the last few)."""
    if raw is None:
        return True
    f_cycle = _cycle(raw["gfs_cycle"])
    if f_cycle is None or cycle <= f_cycle:
        return False
    checked = _cycle(gap["checked_cycle"])
    if checked is not None and cycle <= checked:
        return False                 # already tried this cycle: no change
    if gap["end_utc"] is None:
        return True                  # still silent: the gap runs into the forecast
    made = parse_utc(raw["made_utc"][:16])
    return made < parse_utc(gap["end_utc"]) + timedelta(hours=SETTLE_HOURS)


def gap_alt(con, b, gap, t0):
    """Float altitude for a gap: the median before it, unless she was still
    climbing then (the median after the gap differs by over 2 km)."""
    before = recent_alt(con, b, t0) or recent_alt(con, b, t0, hours=12)
    after = None
    if gap["end_utc"]:
        t1 = parse_utc(gap["end_utc"])
        after = recent_alt(con, b, t1 + timedelta(hours=3))
    if before is None or (after is not None and abs(after - before) > 2000):
        return after or before or 11000.0
    return before


def rerun(con, b, gap, now, quiet=True):
    """New raw track for ``gap``; returns its forecast id."""
    tx = con.execute("SELECT * FROM transmission WHERE id = ?",
                     (gap["last_tx_id"],)).fetchone()
    t0 = parse_utc(tx["slot_utc"])
    end = parse_utc(gap["end_utc"]) if gap["end_utc"] else \
        now + timedelta(hours=OPEN_GAP_LOOKAHEAD_H)
    hours = math.ceil((end - t0).total_seconds() / 3600) + 1
    alt = gap_alt(con, b, gap, t0)
    meta, pts, _ = run_forecast(t0, tx["lat"], tx["lon"], alt=alt,
                                mode="density", hours=hours, quiet=quiet)
    meta.update(balloon_id=b["id"], purpose="gap", start_grid=tx["grid"],
                start_tx_id=tx["id"],
                notes="gap %d (%s to %s)" % (gap["id"], gap["start_utc"],
                                             gap["end_utc"] or "now"))
    prev = newest(con, gap["id"], "raw")
    if prev is not None:
        old = con.execute("SELECT time_utc, lat, lon FROM forecast_point WHERE "
                          "forecast_id = ? ORDER BY time_utc",
                          (prev["forecast_id"],)).fetchall()
        if len(old) == len(pts) and all(
                o["time_utc"] == t.strftime("%Y-%m-%d %H:%M")
                and abs(o["lat"] - la) < 1e-4 and abs(o["lon"] - lo) < 1e-4
                for o, (t, la, lo, _) in zip(old, pts)):
            con.execute("UPDATE gap SET checked_cycle = ?, updated_utc = ? "
                        "WHERE id = ?", (meta["gfs_cycle"], db.now_utc(), gap["id"]))
            return None              # same track as before: nothing to save
    fid = db.save_forecast(con, meta, pts)
    rows = [(t, la, lo, h, RADIUS_KM + KM_PER_HOUR *
             (t - t0).total_seconds() / 3600) for t, la, lo, h in pts]
    add_track(con, gap["id"], "raw", None, fid, None, rows)
    return fid


def adjust(con, gap, raw):
    """Adjusted track (linear shift onto the next fix) from ``raw``."""
    a = con.execute("SELECT * FROM transmission WHERE id = ?",
                    (gap["last_tx_id"],)).fetchone()
    c = con.execute("SELECT * FROM transmission WHERE id = ?",
                    (gap["next_tx_id"],)).fetchone()
    t0, t1 = parse_utc(a["slot_utc"]), parse_utc(c["slot_utc"])
    pts = [(parse_utc(p["time_utc"]), p["lat"], p["lon"], p["height_m"])
           for p in con.execute("SELECT * FROM gap_point WHERE gap_track_id"
                                " = ? ORDER BY time_utc", (raw["id"],))]
    rl, ro, _ = interp(pts, t1)
    miss = km((rl, ro), (c["lat"], c["lon"]))
    dlat = c["lat"] - rl
    dlon = (c["lon"] - ro + 180) % 360 - 180
    span = (t1 - t0).total_seconds()
    inside = [p for p in pts if t0 <= p[0] < t1]
    end_h = interp(pts, t1)[2]
    inside.append((t1, rl, ro, c["alt_m"] if c["alt_m"] else end_h))
    rows = []
    for t, la, lo, h in inside:
        f = (t - t0).total_seconds() / span
        near = min(t - t0, t1 - t).total_seconds() / 3600
        rows.append((t, la + f * dlat, wrap_lon(lo + f * dlon), h,
                     RADIUS_KM + KM_PER_HOUR * near))
    return add_track(con, gap["id"], "adjusted", "linear-shift",
                     raw["forecast_id"], miss, rows)


def update(con, b, rerun_weather=True, quiet=True):
    """Bring every gap of balloon ``b`` up to date."""
    now = datetime.now(timezone.utc)
    find_gaps(con, b, now)
    con.commit()
    cycle = OpenMeteo._model_run() if rerun_weather else None
    gaps = con.execute("SELECT * FROM gap WHERE balloon_id = ? ORDER BY "
                       "start_utc", (b["id"],)).fetchall()
    runs = adjusted = same = 0
    stopped = None
    for g in gaps:
        raw = newest(con, g["id"], "raw")
        raw_f = raw and con.execute("SELECT * FROM forecast WHERE id = ?",
                                    (raw["forecast_id"],)).fetchone()
        if rerun_weather and not stopped and needs_rerun(raw_f, g, now,
                                                         cycle):
            try:
                fid = rerun(con, b, g, now, quiet)
                con.commit()
                if fid is None:
                    same += 1
                else:
                    runs += 1
                if not quiet:
                    print("  gap %d: re-ran from %s%s" % (
                        g["id"], g["start_utc"], "" if fid else " (no change)"))
            except RateLimited as e:
                stopped = str(e)
            except WeatherError as e:
                print("  gap %d (%s): %s" % (g["id"], g["start_utc"], e))
            raw = newest(con, g["id"], "raw")
        if raw is None or g["next_tx_id"] is None:
            continue
        last = newest(con, g["id"])
        if last["kind"] == "raw" or last["forecast_id"] != raw["forecast_id"]:
            adjust(con, g, raw)
            adjusted += 1
            con.commit()
    n_open = sum(1 for g in gaps if g["next_tx_id"] is None)
    print("Gaps: %d (%d open); %d re-run, %d adjusted%s"
          % (len(gaps), n_open, runs, adjusted,
             ", %d unchanged (not saved)" % same if same else ""))
    if stopped:
        print(stopped)


def show(con, b):
    print("%-4s %-16s %-16s %6s  %-8s %3s %8s" % (
        "gap", "silent from", "heard again", "hours", "track", "v",
        "miss km"))
    for g in con.execute("SELECT * FROM gap WHERE balloon_id = ? ORDER BY "
                         "start_utc", (b["id"],)):
        end = g["end_utc"]
        h = ((parse_utc(end) if end else datetime.now(timezone.utc))
             - parse_utc(g["start_utc"])).total_seconds() / 3600
        t = newest(con, g["id"])
        print("%-4d %-16s %-16s %6.1f  %-8s %3s %8s" % (
            g["id"], g["start_utc"], end or "(silent)", h,
            t["kind"] if t else "-", t["version"] if t else "",
            "%.0f" % t["miss_km"] if t and t["miss_km"] is not None
            else ""))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--balloon", help="name or callsign (default: the one "
                                      "in flight)")
    ap.add_argument("--list", action="store_true", help="list gaps only")
    ap.add_argument("--no-rerun", action="store_true",
                    help="fetch no weather; only find and adjust gaps")
    a = ap.parse_args()
    con = db.connect()
    b = db.balloon(con, a.balloon) if a.balloon else db.default_balloon(con)
    if not a.list:
        update(con, b, not a.no_rerun, quiet=True)
    show(con, b)


if __name__ == "__main__":
    main()
