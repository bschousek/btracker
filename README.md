# btracker: pico balloon tracker

Track a solar-powered WSPR pico balloon and forecast where it goes next.

- **Spots** come from [wspr.live](https://wspr.live).
- **Winds** come from NOAA GFS via the free [Open-Meteo](https://open-meteo.com) API.
- Everything is kept in one SQLite file, `pico.db`, so any map can be redrawn later.

## Why this exists

This project is a step toward automating the whole data pipeline for following a pico balloon: from spots, to positions, to forecasts, to maps.

We used to run trajectories with NOAA's HYSPLIT. That needed clumsy manual steps and large meteorology downloads, often gigabytes per run. So we are trying [Open-Meteo](https://open-meteo.com) instead. Its API serves GFS winds only for the points a path actually reaches, so a run downloads a few megabytes.

The pipeline also aims to be:

- **Persistent:** spots, fixes, forecasts and overnight gap tracks are all kept in `pico.db`, not scattered across files.
- **Repeatable:** every row is timestamped and each forecast records the GFS cycle it used, so a past map can be rebuilt as of its time.
- **Within Open-Meteo's free limits:** downloads are cached by GFS cycle and only re-fetched when a new cycle could change the answer, so routine use stays well under the daily quota.

![Where the model takes her next](examples/bernie/next.png)

### HYSPLIT vs Open-Meteo

HYSPLIT is NOAA's established trajectory model, and its strengths come from that maturity. Its physics is well validated, it can follow vertical motion and hold a balloon on a pressure, density or temperature surface, it can run ensembles of slightly varied starts, and once the weather files are on disk it runs offline. The cost is the inputs: it reads NOAA's own weather file format, which comes in large global files of hundreds of megabytes to gigabytes per run. Getting a run going also meant fetching files, working with an old Fortran program, and handling outputs by hand, which is hard to automate cleanly. Open-Meteo reverses that trade. It is a simple web service that returns the same GFS weather data only for the points a path reaches, so a run downloads a few megabytes, is easy to cache, and fits naturally into a script and a database. Its weaknesses are on our side of the line: the trajectory code is our own, simpler and less tested than HYSPLIT's. It moves the balloon only sideways, with no vertical motion, on a 1� grid, and we depend on a third party's free tier, which limits daily calls and is for non-commercial use only. In our backtest neither approach had real skill beyond 2�3 days, because the uncertainty in the weather forecast itself swamps the differences between them. For a pico balloon, the convenience, repeatability and small downloads of Open-Meteo matter more than HYSPLIT's extra polish.

## Example: Bernie (W0JH)

`examples/bernie/` holds a snapshot of a real flight, Bernie, launched 2026-11-27 from Lake Elmo, MN:

- `pico.db`: about 5,700 spots, 600 transmissions, forecasts and overnight gap tracks.
- The two maps below, drawn from that database.

To try the scripts on it, copy that `pico.db` into the repository root:

```
cp examples/bernie/pico.db .
python polar.py
python next_map.py
python score.py --gaps
```

| The flight so far | Where the model takes her next |
|---|---|
| ![](examples/bernie/polar.png) | ![](examples/bernie/next.png) |

## Setup

Requires Python 3.10+.

```
python -m venv venv
venv/bin/pip install -r requirements.txt      # Windows: venv\Scripts\pip
```

The tracker itself (`predict.py`, `spots.py`, `gaps.py`, `score.py`) needs only the standard library. matplotlib and cartopy are for the maps. Cartopy downloads Natural Earth outlines on first use.

## Your own balloon

1. Edit `BALLOONS` in `init_db.py` with your balloon's details:
   - **Flight start:** spots before this are ignored, which matters if the callsign flew before.
   - **Launch site**
   - **Wake and useful sun angles**
   - **Metres per dBm** for the altitude telemetry
   - **Bands**
   - **Display time zone**
2. Run `python init_db.py` to create `pico.db`, or to update it.

The telemetry decoding is written for the **Zachtek WSPR-TX Pico**:
- The main message carries a 4-character grid, and altitude = power in dBm × `m_per_dbm`.
- A second message 2 minutes later carries the 6-character grid.

## Routine

```
python spots.py                               # new spots -> transmissions -> gaps
python predict.py --latest --float density    # forecast from the newest fix
python next_map.py                            # forecast map
python polar.py                               # whole-flight map
python score.py   [--daily] [--gaps]          # how good were past forecasts?
python gaps.py --list                         # silent periods and their tracks
```

| Script | What it does |
|---|---|
| `db.py` | Schema and helpers ([docs/schema.md](docs/schema.md)). Tables: `balloon`, `spot`, `transmission`, `forecast`, `forecast_point`, `gap`, `gap_track`, `gap_point`, `report`. Every row is timestamped in UTC. |
| `spots.py` | Fetches new spots from wspr.live and folds them into one row per 2-minute slot. Flags implausible altitudes; a flag set by hand is never overwritten. |
| `predict.py` | Trajectory from GFS winds at constant pressure or constant density (`--float density`, better for a superpressure balloon). Uses RK2 with 10-minute steps on a 1° grid. Fetches only the grid points the path reaches. Winds are cached gzipped in `met_om/`, keeping the 2 newest GFS cycles. Each run is saved to the database and exported to `runs/<name>/` (CSV, KML, JSON). |
| `gaps.py` | For each silence longer than 3 h (usually the night, when there's no solar power), runs a track from the last fix. When the balloon is heard again, spreads the miss back over the gap. Each point carries an uncertainty radius of 50 km + 15 km/h. |
| `schema_diagram.py` | Draws `docs/schema.svg` and `.png` from the schema in `db.py`. |
| `score.py` | Forecast error against later fixes, by lead time, by day, or per gap. |
| `polar.py` | Polar map of the whole flight, coloured by lap, with overnight gaps and the forecast. |
| `next_map.py` | Regional forecast map coloured by sun height at the balloon, marking the peak of each awake window. |

## Notes

- Open-Meteo's free API is for non-commercial use, about 10,000 calls a day. A density run costs a few thousand.
- Positions are Maidenhead grid-square centres, so expect about ±55 km north–south and ±80 km east–west for a 4-character grid.
- Forecasts beyond 2–3 days are rough: in back-tests the error grew to thousands of kilometres within a week.

## Author and license

Brian Schousek, KB9TBB. Released under the [MIT License](LICENSE).
