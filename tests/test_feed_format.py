"""feed.geojson is written without whitespace and keeps every geometry exactly."""

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

from radares_anunciados import feed
from radares_anunciados.model import Radar, Stretch
from radares_anunciados.roads.polyline import decode
from radares_anunciados.sources import dgt

FIX = Path(__file__).parent / "fixtures"
RADARS = dgt.parse_all((FIX / "dgt_radares.xml").read_bytes(), None)
EXTRA = [
    Radar(
        id="madrid-1",
        source="madrid",
        kind="fixed",
        name="Radar fijo M-30: túnel",
        lat=40.123456789012345,
        lon=-3.1,
        radius_m=200,
        attribution="Ayuntamiento de Madrid: CC BY 4.0",
    )
]


def compact(text: str) -> str:
    return json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))


def build() -> str:
    return feed.to_geojson(RADARS.radars + EXTRA, RADARS.stretches)


def test_the_feed_is_written_minified():
    text = build()
    assert text == compact(text)
    assert "\n" not in text
    assert "túnel" in text  # not escaped to \\u00fa
    assert feed.dumps({"a": [1, 2]}) == '{"a":[1,2]}'


def test_the_pretty_form_fails_the_same_check():
    pretty = json.dumps(json.loads(build()), ensure_ascii=False, indent=1)
    assert pretty != compact(pretty)


def test_every_geometry_round_trips_to_the_bit():
    doc = json.loads(build())
    assert doc["type"] == "FeatureCollection"
    points = {f["id"]: f["geometry"] for f in doc["features"] if f["geometry"]["type"] == "Point"}
    for r in RADARS.radars + EXTRA:
        assert points[r.id] == {"type": "Point", "coordinates": [r.lon, r.lat]}
    lines = {f["id"]: f for f in doc["features"] if f["geometry"]["type"] == "LineString"}
    for s in RADARS.stretches:
        assert lines[s.id]["geometry"]["coordinates"] == [
            [s.start[1], s.start[0]],
            [s.end[1], s.end[0]],
        ]
        # a section's ends sit bit for bit on its line's ends (the app folds them)
        assert points[f"{s.id}-from"]["coordinates"] == lines[s.id]["geometry"]["coordinates"][0]
        assert points[f"{s.id}-to"]["coordinates"] == lines[s.id]["geometry"]["coordinates"][-1]
    assert len(doc["features"]) == len(RADARS.radars) + len(EXTRA) + len(RADARS.stretches)


def test_a_followed_line_keeps_its_vertices():
    s = Stretch(
        id="s", source="dgt_invive", name="Tramo", road="N-1", start=(1.0, 2.0), end=(1.2, 2.2),
        line=((1.0, 2.0), (1.1, 2.15), (1.2, 2.2)),
    )  # fmt: skip
    (feature,) = json.loads(feed.to_geojson([], [s]))["features"]
    assert feature["geometry"]["coordinates"] == [[2.0, 1.0], [2.15, 1.1], [2.2, 1.2]]


# --- the road of an announced street ------------------------------------------------

ROAD = (((38.0, -1.1), (38.005, -1.101), (38.02, -1.1)), ((38.0, -1.1002), (38.02, -1.1002)))
DAY = date(2026, 12, 22)


def street(slug="calle-mayor", n=3, lines=ROAD, lat=38.0, **kw):
    sid = f"murcia-2026-12-21-{slug}"
    return [
        Radar(
            id=f"{sid}-{i}", source="murcia", kind="mobile_announced",
            name=f"Radar anunciado {slug}",
            lat=lat + i / 100, lon=-1.1, radius_m=478, valid_from=date(2026, 12, 21),
            valid_to=date(2026, 12, 27), street=sid, lines=lines, **kw,
        )
        for i in range(n)
    ]  # fmt: skip


def written(radars) -> dict:
    return {f["id"]: f for f in json.loads(feed.to_geojson(radars))["features"]}


def test_every_circle_names_its_street_and_one_carries_the_road():
    found = written(feed.merge(street() + street("ronda-sur", lat=37.9), DAY))
    assert len(found) == 6
    for slug in ("calle-mayor", "ronda-sur"):
        sid = f"murcia-2026-12-21-{slug}"
        props = [found[f"{sid}-{i}"]["properties"] for i in range(3)]
        assert [p["street"] for p in props] == [sid] * 3
        assert ["lines" in p for p in props] == [True, False, False]
        assert [tuple(decode(part)) for part in props[0]["lines"]] == list(ROAD)


def test_the_road_moves_to_the_next_circle_when_merge_drops_the_first():
    # "calle-abajo" sorts first and takes the spot of "calle-mayor"'s circle 0
    other = street("calle-abajo", n=1, lines=None)
    found = written(feed.merge(other + street(), DAY))
    assert "murcia-2026-12-21-calle-mayor-0" not in found
    kept = [found[f"murcia-2026-12-21-calle-mayor-{i}"]["properties"] for i in (1, 2)]
    assert ["lines" in p for p in kept] == [True, False]
    assert "lines" not in found["murcia-2026-12-21-calle-abajo-0"]["properties"]


def test_the_road_only_adds_two_properties():
    plain = written([replace(r, street=None, lines=None) for r in street()])
    for fid, f in written(street()).items():
        assert f["geometry"] == plain[fid]["geometry"]
        props = dict(f["properties"])
        assert props.pop("street") and (props.pop("lines", None) is not None) == fid.endswith("-0")
        assert props == plain[fid]["properties"]
        assert "street" not in plain[fid]["properties"]


def test_a_dormant_street_keeps_its_road():
    _, history = feed.remember([], street(), DAY, 26)
    dormant, _ = feed.remember(history, [], date(2026, 12, 29), 26)
    props = [f["properties"] for f in written(feed.merge(dormant, date(2026, 12, 29))).values()]
    assert [p["active"] for p in props] == [False] * 3
    assert ["lines" in p for p in props] == [True, False, False]
