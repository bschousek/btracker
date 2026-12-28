# Database schema

Everything lives in one SQLite file, `pico.db`, created by `db.connect()`. The full DDL is in [schema.sql](schema.sql), generated from `db.SCHEMA`.

- **Times:** UTC text, `YYYY-MM-DD HH:MM[:SS]`.
- **Timestamps:** every row records when it was added (`created_utc`, `fetched_utc` or `made_utc`), so a map or report can be rebuilt as of any moment.
- **Derived values:** sun angles, laps and distances from home are computed when needed, not stored.

![pico.db schema](schema.svg)

The diagram ([SVG](schema.svg), [PNG](schema.png)) is drawn from `db.SCHEMA` by `python schema_diagram.py`; re-run it after changing the schema. A simpler version that GitHub draws itself:

```mermaid
erDiagram
    balloon ||--o{ spot : "heard as"
    balloon ||--o{ transmission : sends
    balloon ||--o{ forecast : "forecast for"
    balloon ||--o{ gap : "silent during"
    balloon ||--o{ report : "reported in"
    transmission |o--o{ forecast : "starts"
    forecast ||--|{ forecast_point : "hourly points"
    transmission ||--o{ gap : "last fix before"
    transmission |o--o{ gap : "first fix after"
    gap ||--|{ gap_track : "versions"
    forecast |o--o{ gap_track : "raw run"
    gap_track ||--|{ gap_point : "points"
    forecast |o--o{ report : "used by"

    balloon {
        int id PK
        text name UK
        text callsign
        text flight_start_utc
        text flight_end_utc
        real launch_lat
        real launch_lon
        real wake_sun_deg
        real m_per_dbm
        text display_tz
    }
    spot {
        int id PK
        int balloon_id FK
        text time_utc
        int band
        text rx_sign
        text rx_loc
        int snr
        int distance_km
        int power_dbm
        text tx_loc
    }
    transmission {
        int id PK
        int balloon_id FK
        text slot_utc
        text msg_type
        text grid
        real lat
        real lon
        real alt_m
        int n_rx
        text alt_flag
        text pos_flag
    }
    forecast {
        int id PK
        int balloon_id FK
        int start_tx_id FK
        text made_utc
        text purpose
        text start_utc
        text gfs_cycle
        text float_mode
        real density_kgm3
        real alt_m
    }
    forecast_point {
        int forecast_id PK,FK
        text time_utc PK
        real lat
        real lon
        real height_m
    }
    gap {
        int id PK
        int balloon_id FK
        int last_tx_id FK
        int next_tx_id FK
        text start_utc
        text end_utc
    }
    gap_track {
        int id PK
        int gap_id FK
        int forecast_id FK
        int version
        text kind
        text method
        real miss_km
    }
    gap_point {
        int gap_track_id PK,FK
        text time_utc PK
        real lat
        real lon
        real radius_km
    }
    report {
        int id PK
        int balloon_id FK
        int forecast_id FK
        text kind
        text as_of_utc
        text png_path
    }
```

The diagram shows the key columns only. The tables below list them all.

## balloon
One row per flight. Edit through `init_db.py`.

| Column | Type | Meaning |
|---|---|---|
| id | INTEGER PK | |
| name | TEXT UNIQUE | e.g. Bernie |
| callsign | TEXT | WSPR callsign |
| pronoun | TEXT | for generated text |
| flight_start_utc | TEXT | spots before this are ignored (callsigns get reused) |
| flight_end_utc | TEXT | NULL while flying |
| launch_site, launch_lat, launch_lon | TEXT, REAL | launch point; laps are counted from its longitude |
| home_name, home_lat, home_lon | TEXT, REAL | reference point for "distance from home" |
| wake_sun_deg | REAL | sun angle at which the tracker wakes |
| useful_sun_deg | REAL | sun angle for useful power |
| m_per_dbm | REAL | altitude = power dBm × this (Zachtek: 300) |
| telemetry | TEXT | decoder, e.g. `zachtek` |
| bands | TEXT | e.g. `20m,30m` |
| display_tz | TEXT | IANA zone for labels |
| notes, created_utc | TEXT | |

## spot
Every receiver report, as fetched from wspr.live. `UNIQUE(balloon_id, time_utc, rx_sign, band)`.

| Column | Type | Meaning |
|---|---|---|
| id, balloon_id | INTEGER | |
| time_utc | TEXT | WSPR slot start |
| band, frequency | INTEGER | wspr.live band code (14 = 20 m), Hz |
| tx_sign, tx_loc, power_dbm | TEXT, INTEGER | as decoded |
| rx_sign, rx_loc, rx_lat, rx_lon | TEXT, REAL | the spotter |
| snr, distance_km | INTEGER | |
| source, fetched_utc | TEXT | `wspr.live` and when downloaded |

## transmission
One row per 2-minute slot, derived from spots. `UNIQUE(balloon_id, slot_utc)`.

| Column | Type | Meaning |
|---|---|---|
| id, balloon_id | INTEGER | |
| slot_utc | TEXT | |
| msg_type | TEXT | `main` (4-char grid + altitude) or `type3` (6-char grid) |
| grid, lat, lon | TEXT, REAL | longest locator heard, and its centre |
| alt_m, power_dbm | REAL, INTEGER | altitude for `main` messages only |
| n_rx, best_snr, bands | INTEGER, TEXT | how widely it was heard |
| alt_flag, pos_flag | TEXT | NULL = ok, else why it is suspect |
| flag_by | TEXT | `auto` or `manual`; manual flags are never overwritten |
| created_utc, updated_utc | TEXT | |

## forecast
Every trajectory run.

| Column | Type | Meaning |
|---|---|---|
| id, balloon_id | INTEGER | |
| made_utc | TEXT | when the run was made |
| purpose | TEXT | `routine`, `gap` or `import` |
| start_utc, start_lat, start_lon, start_grid | | start point |
| start_tx_id | INTEGER FK | the fix it started from, if any |
| model, gfs_cycle | TEXT | `gfs/open-meteo`, `YYYY-MM-DD HHz` |
| float_mode | TEXT | `pressure` or `density` |
| pressure_hpa, density_kgm3, alt_m | REAL | float surface |
| step_deg | REAL | wind grid spacing |
| end_utc, folder, notes | TEXT | last point, `runs/<name>` export |

## forecast_point
Hourly track points. PK `(forecast_id, time_utc)`. Columns: `lat`, `lon`, `height_m`.

## gap
Each silence longer than 3 h. `UNIQUE(balloon_id, last_tx_id)`.

| Column | Type | Meaning |
|---|---|---|
| last_tx_id | INTEGER FK | last fix before the silence |
| next_tx_id | INTEGER FK | first fix after; NULL while still silent |
| start_utc, end_utc | TEXT | times of those fixes |
| checked_cycle | TEXT | newest GFS cycle that was tried and changed nothing, so it isn't tried again |
| created_utc, updated_utc | TEXT | |

## gap_track
Versioned best-estimate paths through a gap. The newest version is current. `UNIQUE(gap_id, version)`.

| Column | Type | Meaning |
|---|---|---|
| gap_id, version | INTEGER | |
| kind | TEXT | `raw` (forecast from the last fix) or `adjusted` (corrected to the reappearance) |
| method | TEXT | `linear-shift` for adjusted tracks |
| forecast_id | INTEGER FK | the run behind a raw track |
| miss_km | REAL | raw track vs the reappearance fix |
| made_utc | TEXT | |

## gap_point
PK `(gap_track_id, time_utc)`. Columns: `lat`, `lon`, `height_m`, `radius_km`. The uncertainty radius is 50 km + 15 km per hour away from the nearest fix.

## report
Each dashboard or map made: `kind`, `as_of_utc`, `forecast_id`, `png_path`, `created_utc`, `notes`. Nothing writes to it yet.
