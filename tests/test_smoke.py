"""iss_tracker smoke + maths checks, fully offline.

The plugin's data_dir is seeded with a synthetic CCSDS OEM ephemeris (a
circular 420 km orbit at the ISS's 51.6 deg inclination, sampled every
4 minutes like NASA's file) and a tiny map JPEG, so neither the
trajectory feed nor the Blue Marble download is ever reached.
"""

from __future__ import annotations

import io
import json
import math
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from flask import Flask
from flask.testing import FlaskClient
from PIL import Image

MU = 398600.4418
R_ORBIT = 6378.137 + 420
INC = math.radians(51.6)
STEP = 240


def _circular_state(t: float, t0: float) -> tuple[float, ...]:
    n = math.sqrt(MU / R_ORBIT**3)
    u = n * (t - t0)
    v = R_ORBIT * n
    x, y = R_ORBIT * math.cos(u), R_ORBIT * math.sin(u)
    vx, vy = -v * math.sin(u), v * math.cos(u)
    ci, si = math.cos(INC), math.sin(INC)
    return (x, y * ci, y * si, vx, vy * ci, vy * si)


def _synthetic_oem(t0: float, hours: float = 30) -> str:
    lines = [
        "CCSDS_OEM_VERS = 2.0",
        "META_START",
        "OBJECT_NAME          = ISS",
        "REF_FRAME            = EME2000",
        "META_STOP",
        "COMMENT synthetic test orbit",
    ]
    for k in range(int(hours * 3600 / STEP) + 1):
        t = t0 + k * STEP
        iso = datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%S.000")
        lines.append(iso + " " + " ".join(f"{v:.9f}" for v in _circular_state(t, t0)))
    return "\n".join(lines) + "\n"


def _t0() -> float:
    return (time.time() // STEP) * STEP - 3600


def _plugin(app: Flask) -> Any:
    plugin = app.config["PLUGIN_REGISTRY"].get("iss_tracker")
    assert plugin is not None, "iss_tracker not discovered"
    return plugin


def _seed(app: Flask) -> tuple[Any, float]:
    plugin = _plugin(app)
    data_dir = Path(plugin.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    t0 = _t0()
    (data_dir / "iss_oem.txt").write_text(_synthetic_oem(t0), encoding="utf-8")
    server = plugin.server_module
    month = datetime.now(UTC).month
    map_path = server._map_path(data_dir, month)
    map_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 28), (40, 80, 160)).save(map_path, format="JPEG")
    return server, t0


def _no_network(*_a: Any, **_k: Any) -> Any:
    raise AssertionError("iss_tracker reached the network in an offline test")


@pytest.mark.parametrize("size", ["xs", "sm", "md", "lg"])
def test_iss_tracker_renders(app: Flask, client: FlaskClient, size: str) -> None:
    _seed(app)
    opts = json.dumps(
        {
            "location": {
                "name": "Brussels",
                "latitude": 50.85,
                "longitude": 4.35,
                "timezone": "Europe/Brussels",
            },
            "orbits": "3",
        }
    )
    with patch("urllib.request.urlopen", side_effect=_no_network):
        resp = client.get(f"/_test/render?plugin=iss_tracker&size={size}&opts={opts}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'data-plugin="iss_tracker"' in body
    assert "/plugins/iss_tracker/map/" in body
    assert "alt_km" in body
    assert "Europe/Brussels" in body


def test_fetch_shapes_orbits_place_and_passes(app: Flask) -> None:
    server, _ = _seed(app)
    data_dir = str(_plugin(app).data_dir)
    opts = {"latitude": 50.85, "longitude": 4.35, "label": "Home", "orbits": "2"}
    with patch("urllib.request.urlopen", side_effect=_no_network):
        out = server.fetch(opts, {}, ctx={"data_dir": data_dir})
    assert "error" not in out, out
    assert len(out["orbits"]) == 2
    assert -51.7 <= out["iss"]["lat"] <= 51.7
    # Spherical test orbit over the WGS84 ellipsoid: 420 km at the equator,
    # up to ~434 km where the ellipsoid surface is lower.
    assert 418 < out["iss"]["alt_km"] < 436
    assert 90 < out["period_min"] < 95
    # One lap sampled every minute, start and end included.
    assert 90 <= len(out["orbits"][0]["points"]) <= 97
    assert out["place"] == {"lat": 50.85, "lon": 4.35, "label": "Home"}
    assert isinstance(out["passes"], list)
    assert out["map_url"].startswith("/plugins/iss_tracker/map/")

    with patch("urllib.request.urlopen", side_effect=_no_network):
        off = server.fetch({**opts, "pin": False}, {}, ctx={"data_dir": data_dir})
    assert off["place"] is None and off["passes"] is None


def test_pass_found_under_the_ground_track(app: Flask) -> None:
    """A place right under the station at some moment must see a pass
    that peaks near the zenith around that moment."""
    server, t0 = _seed(app)
    eph = server._load_parsed(Path(_plugin(app).data_dir) / "iss_oem.txt")
    t_over = t0 + 5 * 3600
    pos = server._mat_vec(server._precession(server._jcent(t_over)), server._state(eph, t_over)[0])
    lat, lon, _ = server._geodetic(server._eci_to_ecef(pos, t_over))
    passes = server.find_passes(eph, lat, lon, t_over - 1800, min_el=10, want=1)
    assert passes, "no pass found under the ground track"
    p = passes[0]
    assert p["rise"] < t_over < p["set"]
    assert p["max_el"] >= 80
    assert 3 * 60 < p["set"] - p["rise"] < 12 * 60


def test_hermite_interpolation_is_sub_kilometre(app: Flask) -> None:
    server, t0 = _seed(app)
    eph = server._load_parsed(Path(_plugin(app).data_dir) / "iss_oem.txt")
    t = t0 + 7 * STEP + STEP / 2  # midway between two samples: the worst case
    got = server._state(eph, t)[0]
    want = _circular_state(t, t0)[:3]
    assert math.dist(got, want) < 1.0


def test_missing_feed_gives_a_readable_error(tmp_path: Path, app: Flask) -> None:
    server = _plugin(app).server_module
    with patch("urllib.request.urlopen", side_effect=OSError("offline")):
        out = server.fetch({}, {}, ctx={"data_dir": str(tmp_path)})
    assert out == {"error": "Couldn't reach NASA's ISS trajectory feed right now."}


def test_map_route_rolls_and_sizes(app: Flask, client: FlaskClient) -> None:
    server, _ = _seed(app)
    month = datetime.now(UTC).month
    # Replace the seed with a full-width map whose left half is red, so
    # the roll is visible: centred on 90 E, the middle column is lon 90.
    path = server._map_path(Path(_plugin(app).data_dir), month)
    img = Image.new("RGB", (server.MAP_W, server.MAP_H), (0, 0, 255))
    img.paste((255, 0, 0), (0, 0, server.MAP_W // 2, server.MAP_H))
    img.save(path, format="JPEG")
    resp = client.get(f"/plugins/iss_tracker/map/{month:02d}.jpg?c=90&w=500&v=1")
    assert resp.status_code == 200
    assert resp.mimetype == "image/jpeg"
    with Image.open(io.BytesIO(resp.data)) as out:
        assert out.size[0] == 512
        # Centre 90 E: the left quarter shows lon -90..0 (red), the right
        # quarter lon 180..270 = -180..-90 (red), the middle is blue.
        r, _, b = out.getpixel((out.size[0] // 2, out.size[1] // 2))
        assert b > r
        r, _, b = out.getpixel((10, out.size[1] // 2))
        assert r > b
    assert client.get("/plugins/iss_tracker/map/13.jpg").status_code == 404


def test_map_route_is_render_safe(app: Flask) -> None:
    assert "iss_tracker_admin.serve_map" in app.config["RENDER_SAFE_ENDPOINTS"]


def test_certificate_failure_says_how_to_fix_it(tmp_path: Path, app: Flask) -> None:
    import ssl
    import urllib.error

    server = _plugin(app).server_module
    err = urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))
    with patch("urllib.request.urlopen", side_effect=err):
        out = server.fetch({}, {}, ctx={"data_dir": str(tmp_path)})
    assert "Install Certificates.command" in out["error"]


def test_tank_batch_parses_lightstreamer_snapshot(app: Flask) -> None:
    """A real ISS Live! snapshot batch: urine tank 23 %, waste water 48.49 %."""
    server = _plugin(app).server_module
    batch = (
        "CONOK,Sbf290271245909aaM306T0142164,50000,3000,*\r\n"
        "SUBOK,1,2,3\r\n"
        "U,1,1,23|8146.481916666693|24\r\n"
        "U,1,2,48.490001678466796875|8147.024640555514|24\r\n"
        "LOOP,0\r\n"
    )
    now = datetime(2026, 12, 5, 11, 0, tzinfo=UTC).timestamp()
    out = server.parse_tank_batch(batch, now)
    assert out["urine"] == 23
    assert out["waste"] == 48
    # 8147.02 h, counted from day 1, is 5 December 11:01 UTC.
    assert datetime.fromtimestamp(out["ts"], UTC).strftime("%m-%d %H:%M") == "12-05 11:01"
    assert server.parse_tank_batch("LOOP,0\r\n", now) is None


def test_toilet_option_reads_tanks_and_survives_an_outage(app: Flask) -> None:
    server, _ = _seed(app)
    data_dir = str(_plugin(app).data_dir)
    opts = {"latitude": 50.85, "longitude": 4.35, "toilet": True}
    with patch("urllib.request.urlopen", side_effect=_no_network):
        assert (
            server.fetch({**opts, "toilet": False}, {}, ctx={"data_dir": data_dir})["tanks"] is None
        )
    tank_cache = Path(data_dir) / "tanks.json"
    tank_cache.unlink(missing_ok=True)
    with (
        patch("urllib.request.urlopen", side_effect=_no_network),
        patch.object(server, "_read_tanks", return_value={"urine": 61, "waste": 12, "ts": 1}),
    ):
        out = server.fetch(opts, {}, ctx={"data_dir": data_dir})
    assert out["tanks"] == {"urine": 61, "waste": 12, "ts": 1}
    # A telemetry outage leaves the rest of the widget intact.
    tank_cache.unlink()
    with (
        patch("urllib.request.urlopen", side_effect=_no_network),
        patch.object(server, "_read_tanks", side_effect=OSError("down")),
    ):
        out = server.fetch(opts, {}, ctx={"data_dir": data_dir})
    assert out["tanks"] is None and "error" not in out


def test_uploaded_under_another_folder_name_serves_its_map(tmp_path: Path) -> None:
    """A zip uploaded through the web portal is installed under its top
    folder's name, not "iss_tracker". The map URL and the route must both
    follow that id, or the map never shows."""
    import zipfile

    from app.app_factory import create_app
    from app.authored_widgets import install_archive

    repo = Path(__file__).resolve().parents[3]
    src = Path(__file__).resolve().parents[1]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for f in src.rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts:
                zf.write(f, f"tesserae-widget-iss-tracker/{f.relative_to(src)}")
    data_root = tmp_path / "data"
    installed = install_archive(
        buf.getvalue(),
        data_root=data_root,
        plugins_dir=repo / "plugins",
        schema_path=repo / "schema" / "plugin.schema.json",
    )
    wid = installed["id"]
    assert wid == "tesserae_widget_iss_tracker"

    app = create_app(testing=True, data_root=data_root, plugins_dir=repo / "plugins")
    plugin = app.config["PLUGIN_REGISTRY"].get(wid)
    assert plugin is not None
    assert plugin.server_module.PLUGIN_ID == wid  # noqa: SIM300
    assert f"{wid}_admin.serve_map" in app.config["RENDER_SAFE_ENDPOINTS"]
    # The bundled copy still loads beside it under its own id.
    assert "iss_tracker_admin.serve_map" in app.config["RENDER_SAFE_ENDPOINTS"]

    data_dir = Path(plugin.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "iss_oem.txt").write_text(_synthetic_oem(_t0()), encoding="utf-8")
    server = plugin.server_module
    month = datetime.now(UTC).month
    map_path = server._map_path(data_dir, month)
    map_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 28), (40, 80, 160)).save(map_path, format="JPEG")

    with patch("urllib.request.urlopen", side_effect=_no_network):
        out = server.fetch({}, {}, ctx={"data_dir": str(data_dir)})
    assert out["map_url"].startswith(f"/plugins/{wid}/map/")
    resp = app.test_client().get(out["map_url"] + "&w=512")
    assert resp.status_code == 200 and resp.mimetype == "image/jpeg"
