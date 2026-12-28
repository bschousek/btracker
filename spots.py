"""Download a balloon's WSPR spots from wspr.live into pico.db.

Usage:
    python spots.py                     # the balloon in flight, new spots
    python spots.py --balloon Bernie --since "2026-12-10 00:00"

Spots are fetched by the balloon's callsign, but only within its flight
dates (balloon.flight_start_utc .. flight_end_utc), so two balloons that
used the same callsign never mix.  Each receiver report goes in the spot
table; each 2-minute slot becomes one row in transmission, positioned at
the centre of the longest locator heard.  A 4-character locator is only
good to about +-55 km N-S and +-80 km E-W.

Altitude (Zachtek WSPR-TX Pico): each transmission is a main message
(callsign, 4-char locator, power) and, 2 minutes later, a type 3 message
(hashed callsign, 6-char locator).  The main message's power in dBm x
balloon.m_per_dbm is the altitude.  The type 3 message's power is not
altitude, so those rows get a position but no alt_m.

Suspect altitudes (more than 3000 m from the median of their neighbours
within 3 h, once she has reached float) get alt_flag = 'auto: ...'.  Flags set by hand (flag_by =
'manual') are never overwritten.  Afterwards gaps.py brings the silent
periods up to date, unless --no-gaps.

wspr.live is a free community service: keep queries small (the default
fetches only what's new).
"""
import argparse
import csv
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

import db
from predict import maidenhead_center

API = "https://db1.wspr.live/"
COLS = ["time", "band", "frequency", "tx_sign", "tx_loc", "power",
        "rx_sign", "rx_loc", "rx_lat", "rx_lon", "snr", "distance"]
BAND_NAME = {14: "20m", 10: "30m", 7: "40m", 21: "15m", 28: "10m",
             144: "2m"}
ALT_TOLERANCE_M = 3000


def query(sql):
    url = API + "?" + urllib.parse.urlencode({"query": sql})
    req = urllib.request.Request(url, headers={"User-Agent": "pico-predict/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        text = r.read().decode("utf-8")
    return list(csv.DictReader(text.splitlines()))


def fetch(con, b, since=None):
    """Fetch new spots for balloon ``b``; returns (new count, since)."""
    start = b["flight_start_utc"]
    if since is None:
        last = con.execute("SELECT MAX(time_utc) FROM spot WHERE balloon_id"
                           " = ?", (b["id"],)).fetchone()[0]
        if last:
            # Re-fetch the last hour too: late uploads from receivers.
            since = (datetime.strptime(last[:19], "%Y-%m-%d %H:%M:%S")
                     - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
        else:
            since = start
    since = max(since, start)
    if not re.fullmatch(r"[A-Z0-9/]{3,12}", b["callsign"]):
        sys.exit("Bad callsign in pico.db: %r" % b["callsign"])
    where = "tx_sign = '%s' AND time >= '%s'" % (b["callsign"], since)
    if b["flight_end_utc"]:
        where += " AND time <= '%s'" % b["flight_end_utc"]
    rows = query("SELECT %s FROM wspr.rx WHERE %s ORDER BY time "
                 "FORMAT CSVWithNames" % (",".join(COLS), where))
    now = db.now_utc()
    before = con.total_changes
    con.executemany(
        "INSERT OR IGNORE INTO spot (balloon_id, time_utc, band, frequency,"
        " tx_sign, tx_loc, power_dbm, rx_sign, rx_loc, rx_lat, rx_lon, snr,"
        " distance_km, source, fetched_utc) VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(b["id"], r["time"], int(r["band"]), int(r["frequency"]),
          r["tx_sign"], r["tx_loc"].strip(), int(r["power"]), r["rx_sign"],
          r["rx_loc"], float(r["rx_lat"]), float(r["rx_lon"]), int(r["snr"]),
          int(r["distance"]), "wspr.live", now) for r in rows])
    return con.total_changes - before, since


def derive(b, spots):
    """One transmission dict per slot from the spot rows."""
    slots = {}
    for s in spots:
        slots.setdefault(s["time_utc"], []).append(s)
    rows = []
    for t, ss in sorted(slots.items()):
        locs = [s["tx_loc"] for s in ss
                if re.fullmatch(r"[A-Ra-r]{2}\d{2}([A-Xa-x]{2})?",
                                s["tx_loc"] or "")]
        if not locs:
            continue
        loc = max(locs, key=len)
        loc = loc[:4].upper() + loc[4:].lower()
        lat, lon = maidenhead_center(loc)
        # The type 3 message follows the main one 2 minutes later.
        prev = (datetime.strptime(t[:19], "%Y-%m-%d %H:%M:%S")
                - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
        type3 = prev in slots
        powers = [s["power_dbm"] for s in ss]
        power = max(set(powers), key=powers.count)
        alt = None
        if not type3 and b["m_per_dbm"]:
            alt = float(power * b["m_per_dbm"])
        rows.append({
            "slot_utc": t[:16], "msg_type": "type3" if type3 else "main",
            "grid": loc, "lat": round(lat, 4), "lon": round(lon, 4),
            "alt_m": alt, "power_dbm": power,
            "n_rx": len({s["rx_sign"] for s in ss}),
            "best_snr": max(s["snr"] for s in ss),
            "bands": ",".join(sorted({BAND_NAME.get(s["band"], str(s["band"]))
                                      for s in ss}))})
    flag_altitudes(rows)
    return rows


def flag_altitudes(rows):
    """Mark main-message altitudes far from their neighbours' median.

    Nothing before she first reaches float (75% of the flight's median
    altitude) is judged: the climb is real change, not bad readings."""
    mains = [r for r in rows if r["alt_m"] is not None]
    for r in rows:
        r["alt_flag"] = None
    if not mains:
        return
    alts = sorted(r["alt_m"] for r in mains)
    floor = 0.75 * alts[len(alts) // 2]
    first = next(i for i, r in enumerate(mains) if r["alt_m"] >= floor)
    times = [datetime.strptime(r["slot_utc"], "%Y-%m-%d %H:%M")
             for r in mains]
    for i in range(first, len(mains)):
        r = mains[i]
        near = sorted(m["alt_m"] for j, m in enumerate(mains) if j != i
                      and abs(times[j] - times[i]) <= timedelta(hours=3))
        if len(near) < 3:
            continue
        med = near[len(near) // 2]
        if abs(r["alt_m"] - med) > ALT_TOLERANCE_M:
            r["alt_flag"] = "auto: %.0f m vs neighbours' %.0f m" % (
                r["alt_m"], med)


def build_transmissions(con, b):
    """Bring the transmission table in line with the spots; returns
    (added, changed, total).  Manual flags are kept."""
    spots = con.execute("SELECT * FROM spot WHERE balloon_id = ? ORDER BY "
                        "time_utc", (b["id"],)).fetchall()
    rows = derive(b, spots)
    old = {r["slot_utc"]: r for r in con.execute(
        "SELECT * FROM transmission WHERE balloon_id = ?", (b["id"],))}
    keys = ["msg_type", "grid", "lat", "lon", "alt_m", "power_dbm", "n_rx",
            "best_snr", "bands", "alt_flag"]
    now = db.now_utc()
    added = changed = 0
    for r in rows:
        o = old.get(r["slot_utc"])
        if o is None:
            con.execute(
                "INSERT INTO transmission (balloon_id, slot_utc, %s, "
                "flag_by, created_utc) VALUES (?, ?, %s, ?, ?)"
                % (", ".join(keys), ", ".join("?" * len(keys))),
                [b["id"], r["slot_utc"]] + [r[k] for k in keys] +
                ["auto" if r["alt_flag"] else None, now])
            added += 1
            continue
        manual = o["flag_by"] == "manual"
        if manual:
            r["alt_flag"] = o["alt_flag"]
        if any(o[k] != r[k] for k in keys):
            con.execute(
                "UPDATE transmission SET %s, flag_by = ?, updated_utc = ? "
                "WHERE id = ?" % ", ".join("%s = ?" % k for k in keys),
                [r[k] for k in keys] +
                ["manual" if manual else ("auto" if r["alt_flag"] else None),
                 now, o["id"]])
            changed += 1
    return added, changed, len(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--balloon", help="name or callsign (default: the one "
                                      "in flight)")
    ap.add_argument("--since", help='UTC "YYYY-MM-DD HH:MM" (default: after '
                                    'the newest saved spot)')
    ap.add_argument("--no-gaps", action="store_true",
                    help="don't update gaps afterwards")
    a = ap.parse_args()

    con = db.connect()
    b = db.balloon(con, a.balloon) if a.balloon else db.default_balloon(con)
    try:
        n, since = fetch(con, b, a.since and a.since + ":00")
    except Exception as e:
        sys.exit("wspr.live query failed: %s" % e)
    added, changed, total = build_transmissions(con, b)
    con.commit()
    print("%s (%s): %d new spots since %s UTC; transmissions: %d new, "
          "%d changed, %d total" % (b["name"], b["callsign"], n, since[:16],
                                     added, changed, total))
    last = con.execute("SELECT * FROM transmission WHERE balloon_id = ? "
                       "ORDER BY slot_utc DESC LIMIT 1", (b["id"],)
                       ).fetchone()
    if last:
        print("Newest: %s UTC  %s  (%.3f, %.3f)%s  heard by %d"
              % (last["slot_utc"], last["grid"], last["lat"], last["lon"],
                 "  %.0f m" % last["alt_m"] if last["alt_m"] else "",
                 last["n_rx"]))
    if not a.no_gaps:
        import gaps
        gaps.update(con, b)


if __name__ == "__main__":
    main()
