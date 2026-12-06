# ISS World Tracker: a Tesserae widget

Where the International Space Station is right now, drawn on NASA's Blue
Marble map for the current month, with its ground track for the next few
orbits and the time it next passes over your place.

![ISS World Tracker: map and details, large cell](screenshots/lg.png)

| Full map | One line colour, zoomed 2× | Small cells |
|---|---|---|
| ![Full map layout](screenshots/extra-1.png) | ![Custom colours, zoom 2×](screenshots/extra-2.png) | ![Medium cell](screenshots/md.png) ![Small cell](screenshots/sm.png) ![Extra-small cell](screenshots/xs.png) |

## What it shows

- **The ISS**, at its computed position on the map.
- **The next 1–5 orbits**, as lines, one colour per lap, or one colour with
  later laps dashed.
- **Your place** (optional), as a pin, with the next pass over it: time,
  duration, peak elevation and direction. "Only visible passes" restricts
  this to passes you can see with your own eyes (station sunlit, your sky
  dark).
- **Toilet level** (optional, off by default): how full the station's urine
  tank (what the toilet drains into) and waste-water tank are.
- **Layouts**: *Map and details* (map plus a footer that adapts to the cell),
  or *Full map* (the map fills the cell, with small chips for time, position
  and next pass in a corner; set the cell's padding to 0 for edge to edge).
- **Customisation**: zoom (1×–4×), map centre (ISS, your place or
  Greenwich), map season, and the colour of the ISS marker, the pin and the
  lines (theme colours or a custom colour).

Works at every cell size (xs, sm, md, lg), in every theme and style.

## Settings needed

None. No API keys and no account. The pin uses the place picked in the cell
options, or the location from Tesserae's Settings when that is empty.

## Data sources and network use

All requests are made by `server.py`; `client.js` makes no network calls.

| Host | What | When | Cache |
|---|---|---|---|
| `nasa-public-data.s3.amazonaws.com` | NASA JSC's public ISS trajectory (CCSDS OEM ephemeris, ~15 days ahead) | always | 6 h (15 min retry after a failure) |
| `assets.science.nasa.gov` | NASA Blue Marble Next Generation (topography + bathymetry), one picture per month | once per month used | kept on disk |
| `push.lightstreamer.com` | NASA ISS Live! telemetry, two tank-level signals (`NODE3000005`, `NODE3000008`) | only with *Toilet level* on | 10 min |

Rate limits: none published for these sources. The widget fetches the
trajectory at most every 6 hours and the telemetry at most every 10 minutes,
whatever the number of cells or refreshes.

The ISS Live! telemetry is not a documented API: it is the public
Lightstreamer feed behind NASA's ISS Live! page. If it changes or is down,
the toilet chips simply disappear; the rest of the widget is unaffected.

Everything it stores lives in its own data folder: the trajectory file, a
pass cache, the tank reading, and the prepared monthly maps (about 1–2 MB
each).

## How the position is computed

The ephemeris gives EME2000 state vectors every 4 minutes. The widget
interpolates them (cubic Hermite), converts to Earth-fixed coordinates
(IAU-1976 precession plus Greenwich sidereal time) and then to WGS84
latitude, longitude and altitude. Checked against live trackers to within
about 0.01°. Passes are found by an elevation scan with bisection.

## Tests

Inside a Tesserae checkout, with this folder at `plugins/iss_tracker/`:

```sh
.venv/bin/python -m pytest plugins/iss_tracker -q
node plugins/iss_tracker/tests/track_check.mjs
```

The tests run offline (synthetic ephemeris, no network).

## Licence

AGPL-3.0-or-later, like Tesserae. Map imagery: NASA Earth Observatory, Blue
Marble Next Generation (public domain). Trajectory and telemetry: NASA.
