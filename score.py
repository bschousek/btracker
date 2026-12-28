"""Score forecasts in pico.db against the balloon's actual transmissions.

Usage:
    python score.py                 # every forecast of the balloon in flight
    python score.py 7 12            # forecasts by id
    python score.py --daily         # error at the first fix of each day
                                    # (for long gaps in the fixes)
    python score.py --gaps          # overnight gaps: raw-track miss by length

For each forecast, finds the transmission nearest to +24 h, +48 h, +72 h ...
after its start (within 3 h) and prints the distance in km between the
forecast and where she was heard.  A blank means no fix near that time.
4-character locators are only good to ~50-80 km, so under ~100 km is noise.
Gap forecasts are left out unless named or --gaps.
"""
import argparse
import bisect
from datetime import timedelta

import db
from gaps import interp, km
from predict import parse_utc

LEADS = [24, 48, 72, 96, 120]          # hours
WINDOW = timedelta(hours=3)


def track(con, fid):
    return [(parse_utc(p["time_utc"]), p["lat"], p["lon"], p["height_m"])
            for p in con.execute("SELECT * FROM forecast_point WHERE "
                                 "forecast_id = ? ORDER BY time_utc", (fid,))]


def error_at(pts, fix):
    if not pts or not pts[0][0] <= fix[0] <= pts[-1][0]:
        return None
    la, lo, _ = interp(pts, fix[0])
    return km((la, lo), fix[1:])


def label(f):
    return "%d %s %s" % (f["id"], f["float_mode"][:4],
                         (f["folder"] or f["purpose"]).replace("runs/", ""))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("ids", nargs="*", type=int, help="forecast ids")
    ap.add_argument("--balloon")
    ap.add_argument("--daily", action="store_true")
    ap.add_argument("--gaps", action="store_true")
    a = ap.parse_args()
    con = db.connect()
    b = db.balloon(con, a.balloon) if a.balloon else db.default_balloon(con)
    fixes = [(parse_utc(r["slot_utc"]), r["lat"], r["lon"]) for r in
             con.execute("SELECT * FROM transmission WHERE balloon_id = ? AND"
                         " pos_flag IS NULL ORDER BY slot_utc", (b["id"],))]
    if not fixes:
        raise SystemExit("No transmissions yet: run spots.py first.")

    if a.gaps:
        print("Overnight gaps: how far the raw track missed the reappearance")
        print("%-4s %-16s %6s %8s %10s" % ("gap", "silent from", "hours",
                                           "miss km", "km/hour"))
        for g in con.execute(
                "SELECT g.*, t.miss_km FROM gap g JOIN gap_track t ON "
                "t.gap_id = g.id WHERE g.balloon_id = ? AND t.kind = "
                "'adjusted' AND t.version = (SELECT MAX(version) FROM "
                "gap_track WHERE gap_id = g.id) ORDER BY g.start_utc",
                (b["id"],)):
            h = (parse_utc(g["end_utc"]) - parse_utc(g["start_utc"])
                 ).total_seconds() / 3600
            print("%-4d %-16s %6.1f %8.0f %10.1f" % (
                g["id"], g["start_utc"], h, g["miss_km"], g["miss_km"] / h))
        return

    q = "SELECT * FROM forecast WHERE balloon_id = ?"
    args = [b["id"]]
    if a.ids:
        q += " AND id IN (%s)" % ",".join("?" * len(a.ids))
        args += a.ids
    else:
        q += " AND purpose != 'gap'"
    forecasts = con.execute(q + " ORDER BY start_utc, id", args).fetchall()

    if a.daily:
        t0 = min(parse_utc(f["start_utc"]) for f in forecasts)
        days, seen = [], set()
        for f in fixes:
            if f[0] > t0 and f[0].date() not in seen:
                seen.add(f[0].date())
                days.append(f)
        print("Forecast error (km) at the first fix of each day")
        print("%-30s" % "forecast" + "".join(
            "%7s" % d[0].strftime("%m/%d") for d in days))
        for f in forecasts:
            pts = track(con, f["id"])
            cells = [error_at(pts, d) for d in days]
            print("%-30s" % label(f)[:30] + "".join(
                "%7.0f" % c if c is not None else "%7s" % "" for c in cells))
        return

    ftimes = [f[0] for f in fixes]
    print("Forecast error (km) vs. transmissions, by hours after the start")
    print("%-30s %-10s" % ("forecast", "start") +
          "".join("%7s" % ("+%dh" % h) for h in LEADS) + "  GFS")
    for f in forecasts:
        pts = track(con, f["id"])
        t0 = parse_utc(f["start_utc"])
        cells = []
        for h in LEADS:
            want = t0 + timedelta(hours=h)
            i = bisect.bisect_left(ftimes, want)
            near = [fixes[j] for j in (i - 1, i) if 0 <= j < len(fixes)
                    and abs(fixes[j][0] - want) <= WINDOW]
            e = error_at(pts, min(near, key=lambda x: abs(x[0] - want))) \
                if near else None
            cells.append("%7.0f" % e if e is not None else "%7s" % "")
        print("%-30s %-10s" % (label(f)[:30], t0.strftime("%b %d %H")) +
              "".join(cells) + "  " + (f["gfs_cycle"] or "?"))


if __name__ == "__main__":
    main()
