-- Generated from db.SCHEMA. pico.db is created by db.connect(); this file is for reference.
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
