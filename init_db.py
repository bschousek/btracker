"""Create pico.db (if needed) and add or update the balloons listed here.

Usage:  python init_db.py

Edit BALLOONS to add a flight; re-running updates existing rows by name.
"""
import db

BALLOONS = [
    {"name": "Bernie", "callsign": "W0JH", "pronoun": "she",
     # SARA flew on the same callsign and was down before this date.
     "flight_start_utc": "2026-11-27 00:00:00", "flight_end_utc": None,
     "launch_site": "Lake Elmo, MN", "launch_lat": 44.996,
     "launch_lon": -92.879,
     "home_name": "Lake Elmo", "home_lat": 44.996, "home_lon": -92.879,
     "wake_sun_deg": 7.0, "useful_sun_deg": 11.0, "m_per_dbm": 300.0,
     "telemetry": "zachtek", "bands": "20m,30m",
     "display_tz": "America/Chicago",
     "notes": "Solar-powered pico balloon, Zachtek WSPR-TX Pico. First "
              "spot 2026-11-27 18:34 UTC in EN34."},
]


def main():
    con = db.connect()
    for b in BALLOONS:
        row = con.execute("SELECT id FROM balloon WHERE name = ?",
                          (b["name"],)).fetchone()
        if row:
            con.execute("UPDATE balloon SET %s WHERE id = ?"
                        % ", ".join("%s = ?" % k for k in b),
                        list(b.values()) + [row["id"]])
            print("Updated", b["name"])
        else:
            con.execute("INSERT INTO balloon (%s, created_utc) VALUES "
                        "(%s, ?)" % (", ".join(b), ", ".join("?" * len(b))),
                        list(b.values()) + [db.now_utc()])
            print("Added", b["name"])
    con.commit()


if __name__ == "__main__":
    main()
