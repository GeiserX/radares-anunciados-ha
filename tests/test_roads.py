"""roads.json: polylines, the upstream walk, snapping, stretch lines, gates and the
gates that refuse to publish. Synthetic road networks, no OSM file, no network."""

import json
import math

import pytest

from radares_anunciados.geo import bearing_deg, distance_m
from radares_anunciados.roads import build, pbf
from radares_anunciados.roads.graph import Directed, angle_diff, length_m
from radares_anunciados.roads.pbf import Network
from radares_anunciados.roads.polyline import decode, encode, simplify
from radares_anunciados.roads.snap import snap

ORIGIN = (37.0, -1.0)
PRIMARY, RESIDENTIAL = pbf._CODE["primary"], pbf._CODE["residential"]


def xy(x_m: float, y_m: float) -> tuple[float, float]:
    """(lat, lon) ``x_m`` east and ``y_m`` north of ``ORIGIN``."""
    lat = ORIGIN[0] + y_m / 111_195
    lon = ORIGIN[1] + x_m / (111_195 * math.cos(math.radians(ORIGIN[0])))
    return (lat, lon)


class Builder:
    def __init__(self, bboxes=()):
        self.net = Network(bboxes)
        self.next_id = 1
        self.at: dict[tuple[float, float], int] = {}

    def node(self, x, y):
        if (x, y) not in self.at:
            self.at[(x, y)] = self.next_id
            self.next_id += 1
        return self.at[(x, y)]

    def way(self, pts, code=PRIMARY, ref="", oneway=0, step=None, old_ref=""):
        if step:  # vertices every ``step`` metres along each straight piece
            dense = [pts[0]]
            for (ax, ay), (bx, by) in zip(pts, pts[1:], strict=False):
                n = max(1, round(math.hypot(bx - ax, by - ay) / step))
                dense += [(ax + (bx - ax) * i / n, ay + (by - ay) * i / n) for i in range(1, n + 1)]
            pts = dense
        refs, old = (frozenset(r for r in t.upper().split(";") if r) for t in (ref, old_ref))
        return self.net.add_way(
            [self.node(x, y) for x, y in pts], [xy(x, y) for x, y in pts], code, refs, oneway, old
        )


# --- polylines ---------------------------------------------------------------------


def test_the_polyline_matches_googles_reference_vector():
    points = [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)]
    assert encode(points) == "_p~iF~ps|U_ulLnnqC_mqNvxq`@"
    assert decode("_p~iF~ps|U_ulLnnqC_mqNvxq`@") == points


def test_a_polyline_round_trips_to_five_decimals():
    points = [(37.123456, -1.987654), (37.0, -1.0), (36.99999, -0.99999), (-10.5, 170.25)]
    back = decode(encode(points))
    for p, q in zip(points, back, strict=True):
        assert abs(p[0] - q[0]) <= 0.5e-5 and abs(p[1] - q[1]) <= 0.5e-5
    with pytest.raises(ValueError):
        decode(encode(points)[:-1] + "_")  # a chunk that never ends


def test_douglas_peucker_keeps_the_ends_and_drops_a_straight_midpoint():
    straight = [xy(0, 0), xy(0, 500), xy(0, 1000)]
    assert simplify(straight, 5) == [straight[0], straight[-1]]
    bent = [xy(0, 0), xy(20, 500), xy(0, 1000)]
    assert simplify(bent, 5) == bent  # 20 m off the chord: kept
    assert simplify(bent, 25) == [bent[0], bent[-1]]


# --- the upstream walk ---------------------------------------------------------------


def crossroads(turn_way=None):
    """A radar road heading north from junction J at (0, 0), ref N-1. Into J: N-1 from
    the south, C-1 from the west (a 90 degree turn), a residential lane from the east."""
    b = Builder()
    radar_road = b.way([(0, 0), (0, 600)], ref="N-1", step=100)
    b.way([(0, -3000), (0, 0)], ref="N-1", step=250)
    b.way([(-3000, 0), (0, 0)], ref="C-1", step=250)
    b.way([(3000, 0), (0, 0)], code=RESIDENTIAL, step=250)
    if turn_way:
        b.way(turn_way, step=100)
    return b, radar_road


def walk_from(b, way, point_xy, travel=0.0, metres=1500):
    net = b.net
    at = snap(net, xy(*point_xy))
    assert at is not None and at.way == way
    node = net.way_nodes(way)[at.seg]
    return Directed(net, range(len(net))).upstream(at.point, node, way, travel, metres)


def test_the_upstream_walk_keeps_to_the_same_road_number():
    b, radar_road = crossroads()
    out = walk_from(b, radar_road, (0, 300))
    assert out[0] == pytest.approx(xy(0, 300), abs=1e-7)
    assert abs(length_m(out) - 1500) < 1  # stops at 1,500 m of road
    end = out[-1]
    assert distance_m(end, xy(0, -1200)) < 2  # straight on along N-1, not C-1 or the lane


def test_the_upstream_walk_takes_the_same_road_over_a_straighter_one():
    b = Builder()
    radar_road = b.way([(0, 0), (0, 600)], ref="N-1", step=100)
    b.way([(0, -3000), (0, 0)], step=250)  # straight on, no ref
    b.way([(-2600, -1500), (0, 0)], ref="N-1", step=250)  # the road itself, turning 60 degrees
    out = walk_from(b, radar_road, (0, 300))
    assert out[-1][1] < xy(-500, 0)[1]  # went west with N-1


def test_the_upstream_walk_refuses_a_turn_over_100_degrees():
    b = Builder()
    radar_road = b.way([(0, 0), (0, 600)], ref="N-1", step=100)
    # the only road into J arrives heading 120 degrees from north: a 120 degree turn
    b.way([(-866, 500), (0, 0)], ref="N-1", step=100)
    out = walk_from(b, radar_road, (0, 300))
    assert distance_m(out[-1], xy(0, 0)) < 1  # stopped at the junction
    assert abs(length_m(out) - 300) < 1
    # positive control: arriving at 80 degrees is taken
    b2 = Builder()
    radar_road = b2.way([(0, 0), (0, 600)], ref="N-1", step=100)
    b2.way([(-985, -174), (0, 0)], ref="N-1", step=100)
    assert length_m(walk_from(b2, radar_road, (0, 300))) > 1000


def test_the_upstream_walk_respects_one_way_roads():
    b = Builder()
    radar_road = b.way([(0, 0), (0, 600)], step=100)
    b.way([(0, 0), (0, -2000)], oneway=1, step=250)  # leaves J southwards only
    out = walk_from(b, radar_road, (0, 300))
    assert distance_m(out[-1], xy(0, 0)) < 1


# --- snapping ---------------------------------------------------------------------------


def test_snap_prefers_the_named_road_within_40_m_and_nothing_beyond():
    b = Builder()
    near = b.way([(-500, 5), (500, 5)])
    named = b.way([(-500, 30), (500, 30)], ref="A-7")
    far = Builder()
    far.way([(-500, 50), (500, 50)], ref="A-7")
    p = xy(0, 0)
    assert snap(b.net, p).way == near
    assert snap(b.net, p, frozenset({"A-7"})).way == named
    assert snap(far.net, p, frozenset({"A-7"})) is None
    alone = Builder()
    w = alone.way([(-500, 5), (500, 5)])
    alone.way([(-500, 50), (500, 50)], ref="A-7")  # the road named, but 50 m off
    assert snap(alone.net, p, frozenset({"A-7"})).way == w


# --- stretches ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "km, accepted", [(1.0, True), (1.031, True), (1.25, False), (0.833, False)]
)
def test_the_sidecar_band_accepts_097_and_refuses_080_and_120(km, accepted):
    b = Builder()
    b.way([(0, -500), (0, 1500)], ref="N-1", step=100)
    line = build._route(b.net, xy(0, 0), xy(0, 1000), frozenset({"N-1"}), km)
    assert (line is not None) == accepted
    if accepted:
        assert line[0] == xy(0, 0) and line[-1] == xy(0, 1000)


def test_a_stretch_without_a_road_number_must_stay_on_its_class():
    b = Builder()
    b.way([(0, -200), (0, 400)], step=100)  # primary
    b.way([(0, 400), (0, 1200)], code=RESIDENTIAL, step=100)
    assert build._route(b.net, xy(0, 0), xy(0, 1000), frozenset(), None) is None
    ok = Builder()
    ok.way([(0, -200), (0, 1200)], step=100)
    assert build._route(ok.net, xy(0, 0), xy(0, 1000), frozenset(), None) is not None
    # and no longer than 1.6 x the chord + 500 m: a 3 km detour for a 1 km chord is refused
    detour = Builder()
    detour.way([(0, 0), (1500, 0), (1500, 1000), (0, 1000)], step=100)
    assert build._route(detour.net, xy(0, 0), xy(0, 1000), frozenset(), None) is None


def followed(b, ref, km, end=(0, 1000)):
    return build._route(b.net, xy(0, 0), xy(*end), frozenset({ref}), km)


def test_a_renumbered_road_is_found_by_its_former_number():
    b = Builder()
    b.way([(0, -500), (0, 1500)], ref="MU-9", old_ref="N-301a", step=100)
    line = followed(b, "N-301A", 1.0)
    assert line is not None and abs(length_m(line) - 1000) < 1
    assert followed(b, "N-301A", 1.25) is None  # the km still have to fit
    without = Builder()
    without.way([(0, -500), (0, 1500)], ref="MU-9", step=100)
    assert followed(without, "N-301A", 1.0) is None


def test_the_number_a_road_has_today_wins_over_a_former_one():
    b = Builder()
    b.way([(0, 0), (0, 1000)], ref="MU-9", old_ref="N-1", step=100)  # the straight old road
    b.way([(0, 0), (200, 500), (0, 1000)], ref="N-1", step=100)
    line = followed(b, "N-1", 1.0)
    assert max(p[1] for p in line) > xy(190, 0)[1]


def test_a_former_number_never_moves_a_radar():
    """Snapping, anchors and the walk read ``refs`` alone: the N-1 way 30 m off is taken
    for its number, a way that only used to be the N-1 is not."""
    p, n1 = xy(0, 0), frozenset({"N-1"})
    b = Builder()
    near = b.way([(-500, 5), (500, 5)])
    was = b.way([(-500, 30), (500, 30)], ref="MU-9", old_ref="N-1")
    assert snap(b.net, p, n1).way == near
    assert b.net.refs[was] == {"MU-9"} and b.net.old_refs[was] == n1
    assert b.net.ways_of_ref("N-1") == [] and b.net.ways_of_old_ref("n-1") == [was]
    box = (*xy(-900, -900), *xy(900, 900))
    assert b.net.ref_ways_in_box(n1, *box) == []
    assert b.net.ref_ways_in_box(n1, *box, old=True) == [was]
    named = b.way([(-500, 30), (500, 30)], ref="N-1")  # positive control
    assert snap(b.net, p, n1).way == named


def test_a_point_radar_gets_the_same_answer_with_and_without_old_refs():
    def network(old_ref):
        b = Builder()
        b.way([(0, -3000), (0, 6000)], ref="A-2", step=200)
        b.way([(30, -3000), (30, 6000)], ref="C-1", old_ref=old_ref, step=200)
        return b.net

    feats = [
        point("p", 16, 2000, source="dgt", road_ref="N-2", km=12.0, km_direction="positive"),
        point("q", 16, 5000, source="dgt", road_ref="N-2", km=15.0, km_direction="positive"),
    ]
    plain, former = compute(feats, network("")), compute(feats, network("N-2"))
    assert former.roads["text"] == plain.roads["text"] and former.features == plain.features


@pytest.mark.parametrize("asked, mapped", [("N-VI", "N-6"), ("N-6", "N-VI"), ("N-IIA", "N-2A")])
@pytest.mark.parametrize("key", ["ref", "old_ref"])
def test_a_radial_road_is_found_under_its_other_spelling(asked, mapped, key):
    b = Builder()
    b.way([(0, -500), (0, 1500)], step=100, **{key: mapped})
    assert followed(b, asked, 1.0) is not None


def test_only_the_six_radial_roads_have_another_spelling():
    assert build._with_aliases(frozenset({"N-IV", "A-7"})) == {"N-IV", "N-4", "A-7"}
    for ref in ("N-VII", "N-7", "N-340", "N-11", "A-6", "TE-V-8011"):
        assert build._with_aliases(frozenset({ref})) == {ref}


def test_a_stretch_on_a_former_number_still_gets_its_gates():
    b = Builder()
    b.way([(0, -3000), (0, 6000)], ref="A-9", old_ref="N-VI", oneway=1, step=200)
    b.way([(-20, 6000), (-20, -3000)], ref="A-9", old_ref="N-VI", oneway=1, step=200)
    s = stretch("s", (0, 0), (0, 3000), road="N-6", km_from=10.0, km_to=13.0)
    gates = json.loads(compute([s], b.net).roads["text"])["features"]["s"]["gates"]
    assert [g["bearing"] for g in gates["start"] + gates["end"]] == [0, 180]


# --- a stretch whose road loses its number for a while ----------------------------------------


def through_town(town_m):
    """4 km of road north: the N-332, ``town_m`` of streets with no number in the middle
    (too long a gap for ``route`` to jump), and the N-332 again."""
    b = Builder()
    a, z = 2000 - town_m // 2, 2000 + town_m // 2
    b.way([(0, 0), (0, a)], ref="N-332", step=100)
    b.way([(0, a), (0, z)], code=RESIDENTIAL, step=100)
    b.way([(0, z), (0, 4000)], ref="N-332", step=100)
    return b


def test_a_gap_in_the_number_is_crossed_on_real_roads():
    b = Builder()
    b.way([(0, 0), (0, 3000)], ref="N-332", step=100)
    b.way([(0, 3000), (300, 3800), (0, 4600)], code=RESIDENTIAL, step=100)  # 1,709 m of town
    b.way([(0, 4600), (0, 8000)], ref="N-332", step=100)
    line = followed(b, "N-332", 8.1, end=(0, 8000))
    assert line[0] == xy(0, 0) and line[-1] == xy(0, 8000)
    assert abs(length_m(line) - 8109) < 5
    assert max(p[1] for p in line) > xy(290, 0)[1]  # along the streets, not over the gap


@pytest.mark.parametrize(
    "km, accepted", [(4.0, True), (3.82, True), (4.2, True), (3.78, False), (4.24, False)]
)
def test_a_filled_gap_must_fit_the_km_within_5_percent(km, accepted):
    b = through_town(1000)
    assert (followed(b, "N-332", km, end=(0, 4000)) is not None) == accepted


@pytest.mark.parametrize("town_m, accepted", [(1800, True), (2200, False)])
def test_at_least_half_of_a_filled_line_is_the_road_itself(town_m, accepted):
    b = through_town(town_m)
    assert (followed(b, "N-332", 4.0, end=(0, 4000)) is not None) == accepted


def test_the_former_number_counts_as_the_road_itself():
    def road(old_ref):
        b = Builder()
        b.way([(0, 0), (0, 1000)], ref="N-332", step=100)
        b.way([(0, 1000), (0, 4400)], code=RESIDENTIAL, step=100)
        b.way([(0, 4400), (0, 8000)], ref="MU-9", old_ref=old_ref, step=100)
        return b

    assert followed(road("N-332"), "N-332", 8.0, end=(0, 8000)) is not None
    assert followed(road(""), "N-332", 8.0, end=(0, 8000)) is None  # an eighth of it


def test_a_gap_is_never_filled_without_published_km():
    b = through_town(1000)
    assert followed(b, "N-332", None, end=(0, 4000)) is None


def test_the_line_never_starts_by_driving_backwards():
    """route() joins a published end to the nearest node; on a road with nodes 400 m
    apart that node can lie behind the end."""
    line = [xy(0, 0), xy(0, -150), xy(0, 400), xy(0, 800), xy(0, 1150), xy(0, 1000)]
    assert build.trim_ends(line) == [xy(0, 0), xy(0, 400), xy(0, 800), xy(0, 1000)]


@pytest.mark.parametrize("at_start", [True, False])
def test_the_trim_keeps_a_hairpin_right_after_the_first_node(at_start):
    """A switchback whose road turns back on itself one vertex after the end's node:
    the end projects past each bend's node, but the bends lie far off the straight
    run, so nothing is eaten."""
    zigzag = [xy(0, 0), xy(300, 150), xy(0, 300), xy(300, 450), xy(0, 600), xy(300, 750)]
    line = zigzag if at_start else list(reversed(zigzag))
    assert build.trim_ends(line) == line
    assert abs(length_m(build.trim_ends(line)) - length_m(line)) < 1


def feature(fid, geometry, **props):
    return {"type": "Feature", "id": fid, "geometry": geometry, "properties": props}


def point(fid, x, y, kind="fixed", **props):
    lat, lon = xy(x, y)
    return feature(fid, {"type": "Point", "coordinates": [lon, lat]}, kind=kind, **props)


def stretch(fid, a, b, **props):
    (la, oa), (lb, ob) = xy(*a), xy(*b)
    geometry = {"type": "LineString", "coordinates": [[oa, la], [ob, lb]]}
    return feature(fid, geometry, kind="stretch", **props)


def two_way_network():
    b = Builder()
    b.way([(0, -3000), (0, 6000)], ref="N-1", step=200)
    return b


def compute(features, net):
    return build.compute({"type": "FeatureCollection", "features": features}, net, "2026-10-20", 0)


def test_a_stretch_gets_its_road_and_gates_that_drive_into_it():
    b = two_way_network()
    result = compute([stretch("s", (0, 0), (0, 3000), road="N-1", km_from=10.0, km_to=13.0)], b.net)
    entry = json.loads(result.roads["text"])["features"]["s"]
    line = decode(entry["line"])
    assert line[0] == pytest.approx(xy(0, 0), abs=1e-5)
    assert line[-1] == pytest.approx(xy(0, 3000), abs=1e-5)
    (start,), (end,) = entry["gates"]["start"], entry["gates"]["end"]
    start_pts, end_pts = decode(start["polyline"]), decode(end["polyline"])
    # ends at the stretch's end, driving into it: north at the start, south at the end
    assert distance_m(start_pts[-1], xy(0, 0)) < 2 and distance_m(end_pts[-1], xy(0, 3000)) < 2
    assert angle_diff(bearing_deg(start_pts[0], start_pts[-1]), 0) < 5 and start["bearing"] == 0
    assert angle_diff(bearing_deg(end_pts[0], end_pts[-1]), 180) < 5 and end["bearing"] == 180
    assert abs(length_m(start_pts) - 1500) < 3
    assert result.block["stretches_followed"] == result.block["stretches_with_gates"] == 1


def test_a_point_gets_one_approach_per_direction_on_a_two_way_road():
    b = two_way_network()
    result = compute([point("p", 0, 2000, source="osm")], b.net)
    entry = json.loads(result.roads["text"])["features"]["p"]
    assert sorted(a["bearing"] for a in entry["approaches"]) == [0, 180]
    for a in entry["approaches"]:
        pts = decode(a["polyline"])
        assert distance_m(pts[-1], xy(0, 2000)) < 2  # ends at the radar
        assert abs(length_m(pts) - 1500) < 3
    assert "p" not in result.features  # no signal: no bearing


def test_a_bearing_gives_one_approach_and_the_feed_properties():
    b = two_way_network()
    result = compute([point("p", 0, 2000, source="osm", direction="175")], b.net)
    (only,) = json.loads(result.roads["text"])["features"]["p"]["approaches"]
    assert only["bearing"] == 180
    assert result.features["p"] == {
        "bearing": 180,
        "direction_semantics": "travel",
        "direction_confidence": "low",
        "bearing_source": "osm_tag",
    }


def test_both_directions_publish_no_bearing_and_two_approaches():
    b = two_way_network()
    result = compute([point("p", 0, 2000, source="dgt", direction="both")], b.net)
    assert len(json.loads(result.roads["text"])["features"]["p"]["approaches"]) == 2
    assert result.features == {}


def test_a_section_point_on_a_stretch_end_gets_no_entry():
    b = two_way_network()
    s = stretch("s", (0, 0), (0, 3000), road="N-1")
    lon, lat = s["geometry"]["coordinates"][0]
    folded = feature("s-from", {"type": "Point", "coordinates": [lon, lat]}, kind="section")
    loose = point("loose", 0, 4500, kind="section")
    found = json.loads(compute([s, folded, loose], b.net).roads["text"])["features"]
    assert "s-from" not in found and "loose" in found


def test_kinds_without_a_place_on_the_road_get_nothing():
    b = two_way_network()
    feats = [point("m", 0, 2000, kind="mobile_announced"), point("r", 0, 2000, kind="reported")]
    assert json.loads(compute(feats, b.net).roads["text"])["features"] == {}


def test_roads_json_is_the_same_byte_for_byte_on_every_run():
    b = two_way_network()
    feats = [
        stretch("s", (0, 0), (0, 3000), road="N-1", km_from=10.0, km_to=13.0),
        point("p", 0, 4500, source="osm"),
        point("q", 0, 5000, source="osm", direction="0"),
    ]
    first = compute(feats, b.net).roads["text"]
    assert compute(list(reversed(feats)), b.net).roads["text"] == first
    doc = json.loads(first)
    assert list(doc) == sorted(doc) and doc["version"] == 1 and doc["precision"] == 5
    assert doc["attribution"] == "© OpenStreetMap contributors (ODbL 1.0)"
    assert list(doc["features"]) == sorted(doc["features"])


# --- the gates that stop a bad publish -----------------------------------------------


def test_the_size_gate_fails_an_oversized_file(monkeypatch):
    b = two_way_network()
    feats = [point("p", 0, 2000, source="osm")]
    compute(feats, b.net)  # passes as is
    monkeypatch.setattr(build, "MAX_BYTES", 100)
    with pytest.raises(build.RoadsError, match="over 100"):
        compute(feats, b.net)
    monkeypatch.setattr(build, "MAX_BYTES", 2_000_000)
    monkeypatch.setattr(build, "MAX_GZIP_BYTES", 50)
    with pytest.raises(build.RoadsError, match="gzipped"):
        compute(feats, b.net)


def test_the_coverage_gates_fail_when_too_little_is_followed():
    b = two_way_network()
    on_road = [point(f"p{i}", 0, 200 * i, source="osm") for i in range(3)]
    off_road = [point(f"x{i}", 900, 200 * i, source="osm") for i in range(3)]
    compute(on_road + off_road[:1], b.net)  # 3 of 4: passes
    with pytest.raises(build.RoadsError, match="3 of 6 radars"):
        compute(on_road + off_road, b.net)
    lost = [stretch(f"s{i}", (900, 0), (900, 2000), road="N-9") for i in range(3)]
    with pytest.raises(build.RoadsError, match="0 of 3 stretches"):
        compute(lost, b.net)


def test_coverage_counts_only_what_lies_inside_the_extract():
    """A clip of one province must not fail because the rest of Spain has no roads in it."""
    box = (xy(-1000, -4000)[1], xy(-1000, -4000)[0], xy(1000, 7000)[1], xy(1000, 7000)[0])
    b = Builder([box])
    b.way([(0, -3000), (0, 6000)], ref="N-1", step=200)
    inside = [point(f"in{i}", 0, 500 * i, source="osm") for i in range(10)]
    far = [point(f"far{i}", 50_000, 1000 * i, source="osm") for i in range(100)]
    result = compute(inside + far, b.net)
    assert result.block["points_in_bbox"] == 10
    assert result.block["points_with_approaches"] == 10
    assert result.block["bbox"] == list(box)
    # positive control: with no box, the same feed fails the gate
    b.net.bboxes = []
    with pytest.raises(build.RoadsError, match="10 of 110"):
        compute(inside + far, b.net)


def test_two_extracts_are_two_boxes_and_the_sea_between_is_in_neither():
    spain = (-9.779014, 35.154153, 5.098525, 44.14855)
    canaries = (-18.92352, 26.361175, -12.478753, 30.256481)
    net = Network([spain, canaries])
    assert net.in_bbox((38.0, -1.1)) and net.in_bbox((28.46, -16.25))  # Murcia, Tenerife
    assert not net.in_bbox((33.57, -7.59))  # Casablanca, inside one box around both
    assert not net.in_bbox((33.0, -12.0)) and not net.in_bbox((28.46, -1.1))
    assert Network().in_bbox((33.57, -7.59))  # no extract says its extent
    block = compute([], net).block
    assert block["bbox"] == list(spain) and block["bboxes"] == [list(spain), list(canaries)]


def test_enrich_adds_properties_at_the_end_and_credits_osm_once():
    feed = {
        "type": "FeatureCollection",
        "features": [
            point("a", 0, 0, source="dgt", attribution="DGT"),
            point("b", 0, 0, source="osm", attribution="© OpenStreetMap contributors (ODbL 1.0)"),
            point("c", 0, 0, source="dgt", attribution="DGT"),
        ],
    }
    before = json.loads(json.dumps(feed))
    out = build.enrich(feed, {"a": {"bearing": 12}}, {"a", "b"})
    a, b2, c = out["features"]
    assert list(a["properties"])[-1] == "bearing"
    credit = "DGT; carretera: © OpenStreetMap contributors (ODbL 1.0)"
    assert a["properties"]["attribution"] == credit
    assert b2["properties"] == before["features"][1]["properties"]
    assert c == before["features"][2]
    assert [f["geometry"] for f in out["features"]] == [f["geometry"] for f in before["features"]]


def dual_a2(other_x):
    """The A-2 as two one-way carriageways: northbound at x = 0, southbound at
    ``other_x``; km grow northward."""
    b = Builder()
    b.way([(0, -3000), (0, 8000)], ref="A-2", oneway=1, step=200)
    b.way([(other_x, 8000), (other_x, -3000)], ref="A-2", oneway=1, step=200)
    return b


def official_south(fid="p"):
    return [
        point(fid, -10, 2000, source="dgt", road_ref="A-2", km=12.0, km_direction="negative"),
        point("anchor", 0, 7000, source="dgt", road_ref="A-2", km=17.0, km_direction="positive"),
        # radars that do get approaches, so the coverage gate holds
        *(point(f"f{y}", 0, y, source="osm") for y in (3000, 4000, 5000)),
    ]


def test_an_official_direction_beyond_a_wide_median_publishes_nothing():
    """S1 says the radar watches southbound traffic, but the southbound carriageway
    is 80 m away: an approach on the northbound one would voice the traffic the
    radar does not watch and silence the traffic it does."""
    result = compute(official_south(), dual_a2(-90).net)
    assert "p" not in json.loads(result.roads["text"])["features"]
    assert "p" not in result.features
    (row,) = [r for r in result.rows if r.id == "p"]
    assert row.decision == "no carriageway runs the official direction within 60 m"
    # positive control: the southbound carriageway 30 m away carries the approach
    near = compute(official_south(), dual_a2(-40).net)
    (only,) = json.loads(near.roads["text"])["features"]["p"]["approaches"]
    assert only["bearing"] == 180 and near.features["p"]["bearing"] == 180


def test_gap_fill_connects_same_segment_endpoints_without_backtracking():
    """Two ends on one long segment (1 km apart) must not bounce through an outer
    node to manufacture distance and falsely pass a 3 km published range."""
    b = Builder()
    b.way([(0, -1000), (0, 2000)], ref="N-332", step=3000)
    line = build._route(b.net, xy(0, 0), xy(0, 1000), frozenset({"N-332"}), km=3.0)
    assert line is None
