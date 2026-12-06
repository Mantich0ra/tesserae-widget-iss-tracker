"""ISS World Tracker: where the International Space Station is now, the
ground track of its next few orbits, and when it next passes over a place.

Data comes from two NASA sources, both without an API key:

* **Trajectory.** NASA JSC's Flight Operations Directorate (TOPO office)
  publishes the ISS ephemeris as a CCSDS OEM file: ~15 days of state
  vectors (position + velocity, J2000 / EME2000 frame) every 4 minutes.
  One download covers every render for hours, so the file is cached in
  ``data_dir`` for ``OEM_TTL_S`` and the position, tracks and passes are
  computed locally: the "now" position is never staler than the render.
* **Map.** NASA Earth Observatory's Blue Marble Next Generation, the
  "topography + bathymetry" mosaic for the current month. Downloaded once
  per month on a background thread (it is 2.5 MB, too slow for the
  composer's per-widget budget), cropped to +/-80 deg latitude, shrunk to
  2048 px and served from ``serve_map``, which rolls it so the chosen
  longitude sits in the middle of the picture.

Pass predictions (computed per place) use the 10-minute disk cache
pattern from ``weather_now/server.py``.
"""

from __future__ import annotations

import bisect
import contextlib
import contextvars
import io
import json
import logging
import math
import ssl
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from flask import Blueprint, abort, current_app, request, send_file

from app.plugin_http import decode_body, fetch_text

# The id Tesserae knows this widget by is its folder name, which is not
# always "iss_tracker": an uploaded zip takes the name of its top folder,
# and the catalog installs under the entry's id. The map route is mounted
# at /plugins/<id>/, so every URL and registry lookup uses this.
PLUGIN_ID = Path(__file__).resolve().parent.name
USER_AGENT = "tesserae/0.1 (+iss_tracker)"

log = logging.getLogger(__name__)

# Trajectory feed. The composer gives each widget ~6 s, so the
# synchronous download gets a 5 s budget and no retry (as weather_now).
OEM_URL = "https://nasa-public-data.s3.amazonaws.com/iss-coords/current/ISS_OEM/ISS.OEM_J2K_EPH.txt"
OEM_TTL_S = 6 * 3600  # NASA republishes every day or two; 6 h keeps up with reboosts
OEM_RETRY_S = 15 * 60  # after a failed refresh, keep using the old file this long
HTTP_TIMEOUT_S = 5

# Blue Marble Next Generation, topography + bathymetry, one mosaic per
# month (all 2004 imagery). 5400 x 2700 is the smallest JPEG NASA offers.
MAP_URL = (
    "https://assets.science.nasa.gov/content/dam/science/esd/eo/images/bmng/"
    "bmng-topography-bathymetry/{name}/world.topo.bathy.2004{mm:02d}.3x5400x2700.jpg"
)
MONTH_NAMES = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
MAP_TIMEOUT_S = 60
MAP_RETRY_S = 30 * 60
MAP_LAT = 80  # crop to +/-80 deg: the poles are wasted pixels on a 2:1 cell
MAP_W = 4096  # sharp enough for the 4x zoom on a 1200 px cell
MAP_H = round(MAP_W * (2 * MAP_LAT) / 360)
MAP_WIDTHS = (512, 1024, 1536, 2048, 3072, 4096)

CACHE_TTL_S = 600  # pass predictions, per place
TRACK_STEP_S = 60
PASS_STEP_S = 30
MAX_PASSES = 3

# WGS84 / physical constants (km, s)
RE_KM = 6378.137
FLAT = 1 / 298.257223563
E2 = FLAT * (2 - FLAT)
MU = 398600.4418
SUN_DOWN_DEG = -6.0  # civil twilight: the sky is dark enough to spot the ISS

ORBIT_CHOICES = (1, 2, 3, 4, 5)


# ----------------------------------------------------------------------
# fetch()
# ----------------------------------------------------------------------


def fetch(
    options: dict[str, Any], settings: dict[str, Any], *, ctx: dict[str, Any]
) -> dict[str, Any]:
    del settings
    data_dir = Path(ctx["data_dir"])
    data_dir.mkdir(parents=True, exist_ok=True)
    fresh = bool(ctx.get("fresh"))
    now = time.time()

    eph = _ephemeris(data_dir, now, fresh=fresh)
    if isinstance(eph, str):
        return {"error": eph}

    orbits_n = _int_choice(options.get("orbits"), ORBIT_CHOICES, 3)
    units = "imperial" if str(options.get("units")) == "imperial" else "metric"

    pmat = _precession(_jcent(now))
    pos, vel = _state(eph, now)
    pos_d = _mat_vec(pmat, pos)
    lat, lon, alt = _geodetic(_eci_to_ecef(pos_d, now))
    r = _norm(pos)
    v = _norm(vel)
    # Vis-viva semi-major axis -> orbital period, so each drawn line is
    # one real lap rather than a guessed 92 minutes.
    a = 1 / (2 / r - v * v / MU)
    period_s = 2 * math.pi * math.sqrt(a**3 / MU)

    stop = eph["t"][-1]
    orbits: list[dict[str, Any]] = []
    for k in range(orbits_n):
        start = now + k * period_s
        end = min(stop, start + period_s)
        if end <= start:
            break
        pts = []
        t = start
        while True:
            la, lo, _ = _geodetic(_eci_to_ecef(_mat_vec(pmat, _state(eph, t)[0]), t))
            pts.append([round(lo, 2), round(la, 2)])
            if t >= end:
                break
            t = min(end, t + TRACK_STEP_S)
        orbits.append({"start": round(start), "points": pts})

    place = _place(options)
    passes = None
    if place is not None and _truthy(options.get("next_pass"), True):
        passes = _passes_cached(data_dir, eph, place, options, now, fresh=fresh)

    centre_mode = str(options.get("centre") or "iss")
    # ``centre_lat`` is what a zoomed map centres on vertically.
    if centre_mode == "place" and place is not None:
        centre, centre_lat = round(place["lon"]), place["lat"]
    elif centre_mode == "fixed":
        centre, centre_lat = 0, 0.0
    else:
        centre, centre_lat = round(lon), lat

    month = _map_month(options, now)
    map_path = _ensure_map(data_dir, month)
    result: dict[str, Any] = {
        "now": round(now),
        "iss": {
            "lat": round(lat, 3),
            "lon": round(lon, 3),
            "alt_km": round(alt, 1),
            "speed_kmh": round(v * 3600),
        },
        "period_min": round(period_s / 60, 1),
        "orbits": orbits,
        "place": place,
        "passes": passes,
        "passes_mode": "visible" if options.get("passes") == "visible" else "all",
        "tz": _place_tz(options),
        "units": units,
        "centre": centre,
        "centre_lat": round(centre_lat, 2),
        "map_lat": MAP_LAT,
        "map_url": None,
        "tanks": _tanks(data_dir, now, fresh=fresh)
        if _truthy(options.get("toilet"), False)
        else None,
    }
    if map_path is not None:
        v_tag = int(map_path.stat().st_mtime)
        result["map_url"] = f"/plugins/{PLUGIN_ID}/map/{month:02d}.jpg?c={centre}&v={v_tag}"
    elif not _map_failed_recently(data_dir, month):
        # The picture is still downloading: ask open editors to fetch
        # again shortly so the map appears without another edit.
        result["live_refresh_s"] = 6
    return result


# ----------------------------------------------------------------------
# Toilet level: ISS Live! telemetry
# ----------------------------------------------------------------------
#
# NASA streams station telemetry publicly through Lightstreamer ("ISS
# Live!", adapter set ISSLIVE). Two signals cover the toilet: the urine
# tank the Waste & Hygiene Compartment drains into (NODE3000005) and
# the waste-water tank (NODE3000008), both in percent full. There is no
# REST endpoint, so fetch() opens a short polling session, subscribes
# to both with a snapshot, reads the one batch, and closes the session.

LS_BASE = "https://push.lightstreamer.com/lightstreamer"
LS_CID = "mgQkwtwdysogQz2BJ4Ji kOj2Bg"  # Lightstreamer's public web-client id
TANK_ITEMS = ("NODE3000005", "NODE3000008")  # urine tank, waste-water tank
TANK_TIMEOUT_S = 3


def _tanks(data_dir: Path, now: float, *, fresh: bool = False) -> dict[str, Any] | None:
    """{"urine": %, "waste": %, "ts": epoch} or None when unavailable.
    Cached 10 minutes either way, so a down feed is not retried on every render."""
    path = data_dir / "tanks.json"
    if not fresh and path.exists() and now - path.stat().st_mtime < CACHE_TTL_S:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            return cached or None
        except (json.JSONDecodeError, OSError):
            pass
    try:
        out: dict[str, Any] | None = _read_tanks(now)
    except Exception as err:  # optional extra: the map draws without it
        log.warning("iss_tracker: toilet telemetry failed: %s: %s", type(err).__name__, err)
        out = None
    with contextlib.suppress(OSError):
        path.write_text(json.dumps(out or {}), encoding="utf-8")
    return out


def _ls_post(op: str, form: dict[str, str], query: str = "") -> str:
    url = f"{LS_BASE}/{op}.txt?LS_protocol=TLCP-2.1.0{query}"
    body = urllib.parse.urlencode(form, quote_via=urllib.parse.quote).encode()
    req = urllib.request.Request(
        url,
        data=body,
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=TANK_TIMEOUT_S) as resp:
        return decode_body(resp).decode("utf-8", errors="replace")


def _read_tanks(now: float) -> dict[str, Any] | None:
    opened = _ls_post(
        "create_session",
        {
            "LS_adapter_set": "ISSLIVE",
            "LS_cid": LS_CID,
            "LS_polling": "true",
            "LS_polling_millis": "0",
            "LS_idle_millis": "0",
        },
    )
    first = opened.splitlines()[0].split(",") if opened else []
    if len(first) < 2 or first[0] != "CONOK":
        raise ValueError(f"no session: {opened[:80]!r}")
    session = first[1]
    query = f"&LS_session={urllib.parse.quote(session)}"
    try:
        _ls_post(
            "control",
            {
                "LS_reqId": "1",
                "LS_op": "add",
                "LS_subId": "1",
                "LS_group": " ".join(TANK_ITEMS),
                "LS_schema": "Value TimeStamp",
                "LS_mode": "MERGE",
                "LS_snapshot": "true",
            },
            query,
        )
        batch = _ls_post(
            "bind_session",
            {
                "LS_session": session,
                "LS_polling": "true",
                "LS_polling_millis": "0",
                "LS_idle_millis": "2000",
            },
        )
    finally:
        with contextlib.suppress(Exception):
            _ls_post("control", {"LS_reqId": "2", "LS_op": "destroy"}, query)
    return parse_tank_batch(batch, now)


def parse_tank_batch(batch: str, now: float) -> dict[str, Any] | None:
    """Read ``U,<sub>,<item>,<Value>|<TimeStamp>`` update lines. The
    timestamp is hours since the start of the UTC year, counted from
    day 1 (so 00:00 on 1 January is 24.0)."""
    values: dict[int, tuple[float, float | None]] = {}
    for line in batch.splitlines():
        parts = line.split(",", 3)
        if len(parts) != 4 or parts[0] != "U" or parts[1] != "1":
            continue
        fields = [urllib.parse.unquote(f) for f in parts[3].split("|")]
        try:
            item = int(parts[2])
            value = float(fields[0])
        except (ValueError, IndexError):
            continue
        hours: float | None
        try:
            hours = float(fields[1])
        except (ValueError, IndexError):
            hours = None
        values[item] = (value, hours)
    if 1 not in values and 2 not in values:
        return None
    year_start = datetime(datetime.fromtimestamp(now, UTC).year, 1, 1, tzinfo=UTC).timestamp()
    stamps = [h for _, h in values.values() if h is not None]
    ts = round(year_start + (max(stamps) - 24) * 3600) if stamps else None
    return {
        "urine": round(values[1][0]) if 1 in values else None,
        "waste": round(values[2][0]) if 2 in values else None,
        "ts": ts,
    }


# ----------------------------------------------------------------------
# Options
# ----------------------------------------------------------------------


def _truthy(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _int_choice(value: Any, choices: tuple[int, ...], default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return n if n in choices else default


def _place(options: dict[str, Any]) -> dict[str, Any] | None:
    """The pinned place, or None when the pin is off or has no coordinates.
    The composer promotes a ``location`` pick (or the app-wide location)
    into top-level ``latitude`` / ``longitude``."""
    if not _truthy(options.get("pin"), True):
        return None
    try:
        lat = float(options.get("latitude"))
        lon = float(options.get("longitude"))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return {"lat": round(lat, 4), "lon": round(lon, 4), "label": str(options.get("label") or "")}


def _place_tz(options: dict[str, Any]) -> str | None:
    loc = options.get("location")
    if isinstance(loc, dict) and isinstance(loc.get("timezone"), str) and loc["timezone"]:
        return loc["timezone"]
    return None


def _map_month(options: dict[str, Any], now: float) -> int:
    try:
        m = int(options.get("map_month") or 0)
    except (TypeError, ValueError):
        m = 0
    if 1 <= m <= 12:
        return m
    return datetime.fromtimestamp(now, UTC).month


# ----------------------------------------------------------------------
# Ephemeris: download, parse, interpolate
# ----------------------------------------------------------------------

_EPH_MEMO: dict[str, Any] = {}
_EPH_LOCK = threading.Lock()


def _ephemeris(data_dir: Path, now: float, *, fresh: bool = False) -> dict[str, Any] | str:
    """Parsed ephemeris covering ``now``, or a message for the cell."""
    path = data_dir / "iss_oem.txt"
    retry_mark = data_dir / "iss_oem.retry"
    age = now - path.stat().st_mtime if path.exists() else None
    recently_failed = retry_mark.exists() and now - retry_mark.stat().st_mtime < OEM_RETRY_S
    stale = age is None or age >= OEM_TTL_S or fresh
    if stale and not (recently_failed and path.exists() and not fresh):
        try:
            text = fetch_text(
                OEM_URL, headers={"User-Agent": USER_AGENT}, timeout=HTTP_TIMEOUT_S, retries=0
            )
            parsed = _parse_oem(text)
            if len(parsed["t"]) < 2:
                raise ValueError("no state vectors in the file")
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
            with contextlib.suppress(OSError):
                retry_mark.unlink()
        except Exception as err:  # any failure falls back to the cached file
            log.warning("iss_tracker: trajectory download failed: %s: %s", type(err).__name__, err)
            with contextlib.suppress(OSError):
                retry_mark.touch()
            if not path.exists():
                return _download_error(err)

    eph = _load_parsed(path)
    if eph is None:
        return "NASA's ISS trajectory file couldn't be read. It will be fetched again shortly."
    if not eph["t"][0] <= now < eph["t"][-1]:
        return (
            "The ISS trajectory on file has run out. It will refresh when NASA's feed is reachable."
        )
    return eph


def _download_error(err: Exception) -> str:
    """A message for the cell that says what to fix, where it can."""
    reason = getattr(err, "reason", err)
    if isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(err):
        return (
            "Python on the Tesserae server can't verify HTTPS certificates, so NASA's ISS "
            "feed can't be fetched. On macOS with python.org Python, run "
            "'Install Certificates.command' from the Python folder in Applications."
        )
    if isinstance(reason, TimeoutError) or "timed out" in str(err):
        return "NASA's ISS trajectory feed didn't answer in time. It will be tried again shortly."
    return "Couldn't reach NASA's ISS trajectory feed right now."


def _load_parsed(path: Path) -> dict[str, Any] | None:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    with _EPH_LOCK:
        memo = _EPH_MEMO.get(str(path))
        if memo is not None and memo[0] == mtime:
            return memo[1]
    try:
        parsed = _parse_oem(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if len(parsed["t"]) < 2:
        return None
    with _EPH_LOCK:
        _EPH_MEMO[str(path)] = (mtime, parsed)
    return parsed


def _parse_oem(text: str) -> dict[str, Any]:
    """CCSDS OEM data lines: ``<UTC epoch> x y z vx vy vz`` (km, km/s).
    Header, metadata and comment lines are skipped; repeated epochs at
    segment joins keep the first."""
    ts: list[float] = []
    states: list[tuple[float, ...]] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 7 or not parts[0][:1].isdigit() or "T" not in parts[0]:
            continue
        try:
            t = datetime.fromisoformat(parts[0]).replace(tzinfo=UTC).timestamp()
            vals = tuple(float(p) for p in parts[1:])
        except ValueError:
            continue
        if ts and t <= ts[-1]:
            continue
        ts.append(t)
        states.append(vals)
    return {"t": ts, "s": states}


def _state(
    eph: dict[str, Any], t: float
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Cubic Hermite interpolation of position (using the velocities as
    tangents) between the bracketing 4-minute samples; velocity is
    interpolated linearly. Accurate to well under a kilometre."""
    ts = eph["t"]
    i = bisect.bisect_right(ts, t) - 1
    i = max(0, min(len(ts) - 2, i))
    t0, t1 = ts[i], ts[i + 1]
    h = t1 - t0
    s = (t - t0) / h
    s2, s3 = s * s, s * s * s
    h00 = 2 * s3 - 3 * s2 + 1
    h10 = s3 - 2 * s2 + s
    h01 = -2 * s3 + 3 * s2
    h11 = s3 - s2
    a, b = eph["s"][i], eph["s"][i + 1]
    pos = tuple(h00 * a[k] + h10 * h * a[k + 3] + h01 * b[k] + h11 * h * b[k + 3] for k in range(3))
    vel = tuple(a[k + 3] + s * (b[k + 3] - a[k + 3]) for k in range(3))
    return pos, vel  # type: ignore[return-value]


# ----------------------------------------------------------------------
# Frames: J2000 -> mean of date (IAU 1976 precession) -> Earth-fixed
# (GMST rotation). Nutation (< 20") and polar motion are left out: both
# are far below a pixel on a world map.
# ----------------------------------------------------------------------


def _jcent(t_unix: float) -> float:
    return (t_unix / 86400 + 2440587.5 - 2451545.0) / 36525


def _precession(T: float) -> tuple[tuple[float, float, float], ...]:
    asec = math.pi / (180 * 3600)
    zeta = (2306.2181 * T + 0.30188 * T * T + 0.017998 * T**3) * asec
    z = (2306.2181 * T + 1.09468 * T * T + 0.018203 * T**3) * asec
    theta = (2004.3109 * T - 0.42665 * T * T - 0.041833 * T**3) * asec
    cz, sz = math.cos(zeta), math.sin(zeta)
    cZ, sZ = math.cos(z), math.sin(z)
    ct, st = math.cos(theta), math.sin(theta)
    return (
        (cz * ct * cZ - sz * sZ, -sz * ct * cZ - cz * sZ, -st * cZ),
        (cz * ct * sZ + sz * cZ, -sz * ct * sZ + cz * cZ, -st * sZ),
        (cz * st, -sz * st, ct),
    )


def _mat_vec(
    m: tuple[tuple[float, float, float], ...], v: tuple[float, ...]
) -> tuple[float, float, float]:
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def _gmst(t_unix: float) -> float:
    """Greenwich mean sidereal time in radians (IAU 1982; UTC stands in for UT1)."""
    T = _jcent(t_unix)
    sec = 67310.54841 + (876600 * 3600 + 8640184.812866) * T + 0.093104 * T * T - 6.2e-6 * T**3
    return math.radians((sec % 86400) / 240)


def _eci_to_ecef(r: tuple[float, float, float], t_unix: float) -> tuple[float, float, float]:
    g = _gmst(t_unix)
    c, s = math.cos(g), math.sin(g)
    return (c * r[0] + s * r[1], -s * r[0] + c * r[1], r[2])


def _geodetic(r: tuple[float, float, float]) -> tuple[float, float, float]:
    """Earth-fixed km -> (lat deg, lon deg, altitude km) on WGS84."""
    x, y, z = r
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1 - E2))
    for _ in range(4):
        n = RE_KM / math.sqrt(1 - E2 * math.sin(lat) ** 2)
        lat = math.atan2(z + E2 * n * math.sin(lat), p)
    n = RE_KM / math.sqrt(1 - E2 * math.sin(lat) ** 2)
    alt = (
        p / math.cos(lat) - n
        if abs(lat) < math.radians(89)
        else abs(z) / math.sin(abs(lat)) - n * (1 - E2)
    )
    return math.degrees(lat), math.degrees(lon), alt


def _norm(v: tuple[float, ...]) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def _sun_dir(t_unix: float) -> tuple[float, float, float]:
    """Unit vector to the Sun, mean equator of date (low-precision almanac
    formula, ~0.01 deg: plenty for "is it dark / is the ISS lit")."""
    n = t_unix / 86400 + 2440587.5 - 2451545.0
    L = math.radians((280.460 + 0.9856474 * n) % 360)
    g = math.radians((357.528 + 0.9856003 * n) % 360)
    lam = L + math.radians(1.915) * math.sin(g) + math.radians(0.020) * math.sin(2 * g)
    eps = math.radians(23.439 - 4e-7 * n)
    return (math.cos(lam), math.cos(eps) * math.sin(lam), math.sin(eps) * math.sin(lam))


# ----------------------------------------------------------------------
# Passes over a place
# ----------------------------------------------------------------------


def _passes_cached(
    data_dir: Path,
    eph: dict[str, Any],
    place: dict[str, Any],
    options: dict[str, Any],
    now: float,
    *,
    fresh: bool,
) -> list[dict[str, Any]]:
    visible_only = options.get("passes") == "visible"
    try:
        min_el = max(0.0, min(60.0, float(options.get("min_elevation") or 10)))
    except (TypeError, ValueError):
        min_el = 10.0
    mode = "vis" if visible_only else "all"
    cache_path = data_dir / f"passes_{place['lat']:.3f}_{place['lon']:.3f}_{min_el:g}_{mode}.json"
    if not fresh and cache_path.exists() and now - cache_path.stat().st_mtime < CACHE_TTL_S:
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            # Drop passes that have finished since the cache was written.
            live = [p for p in cached if p.get("set", 0) > now]
            if live or not cached:
                return live
        except (json.JSONDecodeError, OSError):
            pass
    passes = find_passes(
        eph, place["lat"], place["lon"], now, min_el=min_el, visible_only=visible_only
    )
    with contextlib.suppress(OSError):
        cache_path.write_text(json.dumps(passes), encoding="utf-8")
    return passes


def find_passes(
    eph: dict[str, Any],
    lat: float,
    lon: float,
    start: float,
    *,
    min_el: float = 10.0,
    visible_only: bool = False,
    want: int = MAX_PASSES,
) -> list[dict[str, Any]]:
    """Scan the ephemeris from ``start`` for times the ISS climbs above
    ``min_el`` degrees as seen from (lat, lon). Rise and set are refined
    by bisection; a pass already under way at ``start`` is included with
    its rise clamped to ``start``. Each pass reports whether it is
    *visible*: the ISS sunlit while the sky at the place is dark."""
    end = eph["t"][-1] - 1
    pmat = _precession(_jcent(start))
    phi, lam = math.radians(lat), math.radians(lon)
    n = RE_KM / math.sqrt(1 - E2 * math.sin(phi) ** 2)
    obs = (
        n * math.cos(phi) * math.cos(lam),
        n * math.cos(phi) * math.sin(lam),
        n * (1 - E2) * math.sin(phi),
    )
    up = (math.cos(phi) * math.cos(lam), math.cos(phi) * math.sin(lam), math.sin(phi))
    east = (-math.sin(lam), math.cos(lam), 0.0)
    north = (-math.sin(phi) * math.cos(lam), -math.sin(phi) * math.sin(lam), math.cos(phi))

    def look(t: float) -> tuple[float, float, tuple[float, float, float]]:
        r_d = _mat_vec(pmat, _state(eph, t)[0])
        e = _eci_to_ecef(r_d, t)
        rho = (e[0] - obs[0], e[1] - obs[1], e[2] - obs[2])
        rng = _norm(rho)
        el = math.degrees(math.asin((rho[0] * up[0] + rho[1] * up[1] + rho[2] * up[2]) / rng))
        az = (
            math.degrees(
                math.atan2(
                    rho[0] * east[0] + rho[1] * east[1] + rho[2] * east[2],
                    rho[0] * north[0] + rho[1] * north[1] + rho[2] * north[2],
                )
            )
            % 360
        )
        return el, az, r_d

    def visible_at(t: float, r_d: tuple[float, float, float]) -> bool:
        s = _sun_dir(t)
        # Sky dark at the place?
        g = _gmst(t)
        se = (
            math.cos(g) * s[0] + math.sin(g) * s[1],
            -math.sin(g) * s[0] + math.cos(g) * s[1],
            s[2],
        )
        sun_el = math.degrees(math.asin(se[0] * up[0] + se[1] * up[1] + se[2] * up[2]))
        if sun_el > SUN_DOWN_DEG:
            return False
        # ISS outside Earth's (cylindrical) shadow?
        d = r_d[0] * s[0] + r_d[1] * s[1] + r_d[2] * s[2]
        if d > 0:
            return True
        perp = (r_d[0] - d * s[0], r_d[1] - d * s[1], r_d[2] - d * s[2])
        return _norm(perp) > RE_KM

    def crossing(t_lo: float, t_hi: float, rising: bool) -> float:
        for _ in range(7):  # 30 s / 2^7 < 0.25 s
            mid = (t_lo + t_hi) / 2
            above = look(mid)[0] >= min_el
            if above == rising:
                t_hi = mid
            else:
                t_lo = mid
        return t_hi if rising else t_lo

    out: list[dict[str, Any]] = []
    t = start
    el, _, _ = look(t)
    in_pass = el >= min_el
    rise = start
    best = (el, start)
    seen_visible = False
    while t < end and len(out) < want:
        t_next = min(end, t + PASS_STEP_S)
        el_n, _, r_n = look(t_next)
        if not in_pass and el_n >= min_el:
            in_pass = True
            rise = crossing(t, t_next, rising=True)
            best = (el_n, t_next)
            seen_visible = False
        if in_pass:
            if el_n > best[0]:
                best = (el_n, t_next)
            if el_n >= min_el and visible_at(t_next, r_n):
                seen_visible = True
            if el_n < min_el or t_next >= end:
                set_t = crossing(t, t_next, rising=False) if el_n < min_el else t_next
                in_pass = False
                _, rise_az, rise_r = look(rise)
                _, set_az, set_r = look(set_t)
                # A short pass can fall between samples: check its ends too.
                vis = seen_visible or visible_at(rise, rise_r) or visible_at(set_t, set_r)
                if vis or not visible_only:
                    out.append(
                        {
                            "rise": round(rise),
                            "set": round(set_t),
                            "max_t": round(best[1]),
                            "max_el": round(best[0]),
                            "rise_az": round(rise_az),
                            "set_az": round(set_az),
                            "visible": vis,
                            "under_way": rise <= start,
                        }
                    )
        t = t_next
    return out


# ----------------------------------------------------------------------
# Blue Marble map: background download, crop, roll, serve
# ----------------------------------------------------------------------

_MAP_THREADS: dict[str, threading.Thread] = {}
_MAP_LOCK = threading.Lock()
_ROLLED: OrderedDict[tuple[str, int, int, float], bytes] = OrderedDict()
_ROLLED_MAX = 12


def _map_path(data_dir: Path, month: int) -> Path:
    return data_dir / "maps" / f"bmng_{month:02d}_{MAP_W}.jpg"


def _best_map(data_dir: Path, month: int) -> Path | None:
    """The month's map at ``MAP_W``, else one prepared at an older width
    (kept in use while the sharper one downloads)."""
    path = _map_path(data_dir, month)
    if path.exists():
        return path
    older = sorted((data_dir / "maps").glob(f"bmng_{month:02d}_*.jpg"))
    return older[-1] if older else None


def _map_failed_recently(data_dir: Path, month: int) -> bool:
    err = _map_path(data_dir, month).with_suffix(".err")
    return err.exists() and time.time() - err.stat().st_mtime < MAP_RETRY_S


def _ensure_map(data_dir: Path, month: int) -> Path | None:
    """The month's prepared map, or None while it downloads. Starts at
    most one download per month; a failure waits ``MAP_RETRY_S`` before
    the next try, and the cell draws its tracks on a plain ground."""
    path = _map_path(data_dir, month)
    if path.exists():
        return path
    fallback = _best_map(data_dir, month)
    if _map_failed_recently(data_dir, month):
        return fallback
    key = str(path)
    with _MAP_LOCK:
        running = _MAP_THREADS.get(key)
        if running is not None and running.is_alive():
            return fallback
        # copy_context() carries this fetch's network capability scope
        # into the thread, so the download is held to the manifest's
        # ``requires`` like the rest of fetch().
        run = contextvars.copy_context().run
        thread = threading.Thread(
            target=run, args=(_download_map, path, month), name=f"iss-map-{month:02d}", daemon=True
        )
        _MAP_THREADS[key] = thread
        thread.start()
    return fallback


def _download_map(path: Path, month: int) -> None:
    from PIL import Image

    url = MAP_URL.format(name=MONTH_NAMES[month - 1], mm=month)
    err = path.with_suffix(".err")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=MAP_TIMEOUT_S) as resp:
            raw = decode_body(resp)
        with Image.open(io.BytesIO(raw)) as src:
            img = src.convert("RGB")
        w, h = img.size
        top = round((90 - MAP_LAT) / 180 * h)
        img = img.crop((0, top, w, h - top)).resize((MAP_W, MAP_H), Image.Resampling.LANCZOS)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        img.save(tmp, format="JPEG", quality=88, optimize=True)
        tmp.replace(path)
        with contextlib.suppress(OSError):
            err.unlink()
    except Exception as exc:
        # Logged as well as noted on disk: on a server, the log is where a
        # missing map gets diagnosed (blocked egress, certificates, a
        # moved NASA file). The next try waits MAP_RETRY_S.
        log.warning(
            "iss_tracker: Blue Marble map download failed (%s): %s: %s",
            url,
            type(exc).__name__,
            exc,
        )
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
            err.write_text(f"{type(exc).__name__}: {exc}", encoding="utf-8")


def _rolled_map(path: Path, centre: int, width: int) -> bytes:
    """The map shifted so longitude ``centre`` is the middle column, at
    ``width`` px. Memoised: a panel re-renders with the same few values."""
    from PIL import Image

    mtime = path.stat().st_mtime
    key = (str(path), centre, width, mtime)
    with _MAP_LOCK:
        hit = _ROLLED.get(key)
        if hit is not None:
            _ROLLED.move_to_end(key)
            return hit
    with Image.open(path) as src:
        img = src.convert("RGB")
    w, h = img.size
    dx = round(centre / 360 * w) % w
    if dx:
        rolled = Image.new("RGB", (w, h))
        rolled.paste(img.crop((dx, 0, w, h)), (0, 0))
        rolled.paste(img.crop((0, 0, dx, h)), (w - dx, 0))
        img = rolled
    if width < w:
        img = img.resize((width, round(h * width / w)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    out = buf.getvalue()
    with _MAP_LOCK:
        _ROLLED[key] = out
        while len(_ROLLED) > _ROLLED_MAX:
            _ROLLED.popitem(last=False)
    return out


# Read-only picture route the renderer loads without a login session.
# Blueprint names are app-wide, so this one carries the id too: two copies
# of the widget under different ids then load side by side.
_BP_NAME = f"{PLUGIN_ID}_admin"
RENDER_SAFE_ENDPOINTS: tuple[str, ...] = (f"{_BP_NAME}.serve_map",)


def blueprint() -> Blueprint:
    bp = Blueprint(_BP_NAME, __name__)

    @bp.get("/map/<int:month>.jpg")
    def serve_map(month: int) -> Any:
        if not 1 <= month <= 12:
            abort(404)
        plugin = current_app.config["PLUGIN_REGISTRY"].get(PLUGIN_ID)
        if plugin is None:
            abort(404)
        path = _best_map(Path(plugin.data_dir), month)
        if path is None:
            abort(404)
        try:
            centre = int(request.args.get("c", 0))
        except ValueError:
            centre = 0
        centre = ((centre + 180) % 360) - 180
        try:
            want = int(request.args.get("w", MAP_W))
        except ValueError:
            want = MAP_W
        width = next((w for w in MAP_WIDTHS if w >= want), MAP_W)
        resp = send_file(io.BytesIO(_rolled_map(path, centre, width)), mimetype="image/jpeg")
        # ``v`` is the prepared file's mtime, so a versioned URL never changes meaning.
        if request.args.get("v"):
            resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    return bp
