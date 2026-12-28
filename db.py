"""The pico balloon database (./pico.db, SQLite): schema and shared helpers.

Tables
  balloon         one row per flight: who, when, and the numbers the
                  dashboards need (wake sun angle, altitude rule, ...)
  spot            every receiver report from wspr.live, as fetched
  transmission    one row per 2-minute WSPR slot: position, altitude, flags
  forecast        every trajectory run: start, settings, GFS cycle
  forecast_point  hourly track points of each forecast
  gap             each silent period: last fix before, first fix after
  gap_track       versioned best-estimate paths through each gap, with an
                  uncertainty radius per point (raw re-run, then adjusted)
  report          each dashboard made: as-of time, forecast used, PNG

Every row carries a UTC timestamp of when it was added (created_utc, or
fetched_utc for spots), so a report can be rebuilt "as of" its time.  Times
are stored as text "YYYY-MM-DD HH:MM[:SS]" in UTC.
"""
import os
import sqlite3
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "pico.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS balloon (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,
    callsign        TEXT NOT NULL,
    pronoun         TEXT,
    flight_start_utc TEXT NOT NULL,     -- spots before this belong to others
    flight_end_utc  TEXT,               -- NULL while flying
    launch_site     TEXT,
    launch_lat      REAL,
    launch_lon      REAL,
    home_name       TEXT,               -- "miles from <home>"
    home_lat        REAL,
    home_lon        REAL,
    wake_sun_deg    REAL,               -- sun angle she wakes at
    useful_sun_deg  REAL,               -- sun angle for useful power
    m_per_dbm       REAL,               -- altitude = power dBm x this
    telemetry       TEXT,               -- e.g. 'zachtek'
    bands           TEXT,               -- e.g. '20m,30m'
    display_tz      TEXT,               -- e.g. 'America/Chicago'
    notes           TEXT,
    created_utc     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS spot (
    id          INTEGER PRIMARY KEY,
    balloon_id  INTEGER NOT NULL REFERENCES balloon(id),
    time_utc    TEXT NOT NULL,
    band        INTEGER,                -- wspr.live band code (14 = 20m)
    frequency   INTEGER,                -- Hz
    tx_sign     TEXT,
    tx_loc      TEXT,
    power_dbm   INTEGER,
    rx_sign     TEXT NOT NULL,
    rx_loc      TEXT,
    rx_lat      REAL,
    rx_lon      REAL,
    snr         INTEGER,
    distance_km INTEGER,
    source      TEXT NOT NULL,          -- 'wspr.live' or 'import:<file>'
    fetched_utc TEXT NOT NULL,
    UNIQUE (balloon_id, time_utc, rx_sign, band)
);
CREATE INDEX IF NOT EXISTS spot_time ON spot (balloon_id, time_utc);

CREATE TABLE IF NOT EXISTS transmission (
    id          INTEGER PRIMARY KEY,
    balloon_id  INTEGER NOT NULL REFERENCES balloon(id),
    slot_utc    TEXT NOT NULL,
    msg_type    TEXT NOT NULL,          -- 'main' or 'type3'
    grid        TEXT NOT NULL,          -- longest locator heard
    lat         REAL NOT NULL,          -- centre of that locator
    lon         REAL NOT NULL,
    alt_m       REAL,                   -- main messages only
    power_dbm   INTEGER,
    n_rx        INTEGER,
    best_snr    INTEGER,
    bands       TEXT,
    alt_flag    TEXT,                   -- NULL = ok, else why it's suspect
    pos_flag    TEXT,                   -- NULL = ok, else why it's suspect
    flag_by     TEXT,                   -- 'auto' or 'manual' (manual wins)
    created_utc TEXT NOT NULL,
    updated_utc TEXT,
    UNIQUE (balloon_id, slot_utc)
);

CREATE TABLE IF NOT EXISTS forecast (
    id            INTEGER PRIMARY KEY,
    balloon_id    INTEGER REFERENCES balloon(id),
    made_utc      TEXT NOT NULL,
    purpose       TEXT NOT NULL,        -- 'routine', 'gap', 'import'
    start_utc     TEXT NOT NULL,
    start_lat     REAL NOT NULL,
    start_lon     REAL NOT NULL,
    start_grid    TEXT,
    start_tx_id   INTEGER REFERENCES transmission(id),
    model         TEXT NOT NULL,        -- 'gfs/open-meteo'
    gfs_cycle     TEXT,                 -- 'YYYY-MM-DD HHz', NULL if unknown
    float_mode    TEXT NOT NULL,        -- 'pressure' or 'density'
    pressure_hpa  REAL,
    density_kgm3  REAL,
    alt_m         REAL,
    step_deg      REAL,
    end_utc       TEXT,                 -- last track point
    folder        TEXT,                 -- runs/<name>, if exported
    notes         TEXT
);
CREATE INDEX IF NOT EXISTS forecast_start ON forecast (balloon_id, start_utc);

CREATE TABLE IF NOT EXISTS forecast_point (
    forecast_id INTEGER NOT NULL REFERENCES forecast(id) ON DELETE CASCADE,
    time_utc    TEXT NOT NULL,
    lat         REAL NOT NULL,
    lon         REAL NOT NULL,
    height_m    REAL,
    PRIMARY KEY (forecast_id, time_utc)
);

CREATE TABLE IF NOT EXISTS gap (
    id            INTEGER PRIMARY KEY,
    balloon_id    INTEGER NOT NULL REFERENCES balloon(id),
    last_tx_id    INTEGER NOT NULL REFERENCES transmission(id),
    next_tx_id    INTEGER REFERENCES transmission(id),   -- NULL: still silent
    start_utc     TEXT NOT NULL,        -- time of last_tx
    end_utc       TEXT,                 -- time of next_tx
    checked_cycle TEXT,                 -- newest GFS cycle tried that changed nothing
    created_utc   TEXT NOT NULL,
    updated_utc   TEXT,
    UNIQUE (balloon_id, last_tx_id)
);

CREATE TABLE IF NOT EXISTS gap_track (
    id           INTEGER PRIMARY KEY,
    gap_id       INTEGER NOT NULL REFERENCES gap(id) ON DELETE CASCADE,
    version      INTEGER NOT NULL,      -- 1, 2, ... newest is current
    kind         TEXT NOT NULL,         -- 'raw' or 'adjusted'
    method       TEXT,                  -- 'linear-shift' for kind adjusted
    forecast_id  INTEGER REFERENCES forecast(id),
    miss_km      REAL,                  -- raw track vs reappearance fix
    made_utc     TEXT NOT NULL,
    UNIQUE (gap_id, version)
);

CREATE TABLE IF NOT EXISTS gap_point (
    gap_track_id INTEGER NOT NULL REFERENCES gap_track(id) ON DELETE CASCADE,
    time_utc     TEXT NOT NULL,
    lat          REAL NOT NULL,
    lon          REAL NOT NULL,
    height_m     REAL,
    radius_km    REAL,                  -- uncertainty
    PRIMARY KEY (gap_track_id, time_utc)
);

CREATE TABLE IF NOT EXISTS report (
    id           INTEGER PRIMARY KEY,
    balloon_id   INTEGER NOT NULL REFERENCES balloon(id),
    kind         TEXT NOT NULL,         -- 'dashboard', 'logbook', ...
    as_of_utc    TEXT NOT NULL,
    forecast_id  INTEGER REFERENCES forecast(id),
    png_path     TEXT,
    created_utc  TEXT NOT NULL,
    notes        TEXT
);
"""


def now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def connect(path=DB_PATH):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    for table, col, decl in MIGRATIONS:
        if col not in [r[1] for r in con.execute(f"PRAGMA table_info({table})")]:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    return con


# Columns added after a database was first created: (table, column, type).
MIGRATIONS = [("gap", "checked_cycle", "TEXT")]


def balloon(con, name_or_call):
    """The balloon row for a name, or the flying balloon for a callsign."""
    r = con.execute("SELECT * FROM balloon WHERE name = ? COLLATE NOCASE",
                    (name_or_call,)).fetchone()
    if r is None:
        r = con.execute(
            "SELECT * FROM balloon WHERE callsign = ? COLLATE NOCASE "
            "ORDER BY flight_end_utc IS NULL DESC, flight_start_utc DESC",
            (name_or_call,)).fetchone()
    if r is None:
        raise SystemExit("No balloon named %r in pico.db" % name_or_call)
    return r


def default_balloon(con):
    """The one balloon in flight, if exactly one is."""
    rows = con.execute("SELECT * FROM balloon WHERE flight_end_utc IS NULL"
                       ).fetchall()
    if len(rows) != 1:
        raise SystemExit("Name the balloon with --balloon (%d in flight)"
                         % len(rows))
    return rows[0]


def save_forecast(con, meta, pts):
    """Insert a forecast and its points; returns its id.

    ``meta`` holds forecast columns; ``pts`` are (datetime, lat, lon, h)."""
    meta = dict(meta)
    meta.setdefault("made_utc", now_utc())
    meta["end_utc"] = pts[-1][0].strftime("%Y-%m-%d %H:%M") if pts else None
    cols = ", ".join(meta)
    cur = con.execute("INSERT INTO forecast (%s) VALUES (%s)"
                      % (cols, ", ".join("?" * len(meta))),
                      list(meta.values()))
    fid = cur.lastrowid
    con.executemany(
        "INSERT OR REPLACE INTO forecast_point VALUES (?, ?, ?, ?, ?)",
        [(fid, t.strftime("%Y-%m-%d %H:%M"), round(la, 4), round(lo, 4),
          None if h is None else round(h)) for t, la, lo, h in pts])
    return fid
