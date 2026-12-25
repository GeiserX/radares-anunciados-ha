"""One announced street is one street on the map, in its own district.

Murcia's districts lie 2 km apart and most have a "Calle Mayor": the feed once drew
the one of Los Dolores at four spots, two of them in Puente Tocinos and Barrio del
Progreso. The real cases read the Overpass answer in ``overpass_weeks.json``; the
others are drawn in metres around a made-up district.
"""

import json
from pathlib import Path

import pytest

from radares_anunciados.geo import EARTH_M, connected, distance_m
from radares_anunciados.geocode import Found, choose
from radares_anunciados.sources import leon, murcia
from radares_anunciados.streets import (
    CLIP_M,
    Announced,
    place,
    places_query,
    ways_query,
)

FIX = Path(__file__).parent / "fixtures"
WEEKS = json.loads((FIX / "overpass_weeks.json").read_text("utf-8"))["elements"]
MAYOR = Announced("Calle Mayor", "Los Dolores")
LOS_DOLORES = (37.9769428, -1.105154)
# Published by mistake as "Calle Mayor (Los Dolores)" in December 2026
WRONG = {"Puente Tocinos": (37.9902198, -1.1100701), "Progreso": (37.9675594, -1.1143811)}
RIGHT = [(37.9735649, -1.1011592), (37.9766325, -1.1041581)]
# Real place nodes; the saved answer holds only the districts of its lists
DISTRICTS = {
    "Puente Tocinos": (37.9929006, -1.1022155),
    "Barrio del Progreso": (37.9649426, -1.1193736),
    "Patiño": (37.9639713, -1.1273695),
}

O = (38.0, -1.1)  # noqa: E741  the made-up district
M = 180 / 3.141592653589793 / EARTH_M  # degrees of latitude in a metre


def at(north, east):
    """The point so many metres north and east of ``O``."""
    return O[0] + north * M, O[1] + east * M / 0.7880107536067219  # cos 38


def node(name, point, kind=None):
    tags = {"name": name} | ({"place": kind} if kind else {})
    return {"type": "node", "id": 1, "lat": point[0], "lon": point[1], "tags": tags}


def way(id_, name, *points, **tags):
    geometry = [{"lat": a, "lon": b} for a, b in points]
    return {"type": "way", "id": id_, "tags": {"name": name, **tags}, "geometry": geometry}


def centres(item, *elements, geocoder=None, radius=150):
    answer = json.dumps({"elements": list(elements)}).encode()
    return place([item], answer, radius, geocoder)[item].centres


def near(found, point, metres):
    return any(distance_m(c, point) < metres for c in found)


HERE = Announced("Calle Mayor", "Aquí")
AQUI = node("Aquí", O, "suburb")


# ---- the real case --------------------------------------------------------------


def test_calle_mayor_of_los_dolores_is_only_the_one_of_los_dolores():
    found = centres(MAYOR, *WEEKS, radius=478)
    assert found and all(distance_m(c, LOS_DOLORES) < 700 for c in found)
    assert all(near(found, c, 1) for c in RIGHT)  # the two right circles are where they were
    for wrong in WRONG.values():
        assert not near(found, wrong, 1000)


def test_without_its_own_calle_mayor_on_the_map_it_takes_no_neighbours():
    others = [
        e
        for e in WEEKS
        if e["type"] != "way"
        or e["tags"].get("name") != "Calle Mayor"
        or all(distance_m((g["lat"], g["lon"]), LOS_DOLORES) > 700 for g in e["geometry"])
    ]
    assert len(others) < len(WEEKS)
    districts = [node(n, p, "suburb") for n, p in DISTRICTS.items()]
    assert centres(MAYOR, *others, *districts, radius=478) == []


@pytest.mark.parametrize(
    "street, district",
    [
        ("Costera Norte", "Cabezo de Torres"),  # 1.5 km from it, 0.4 km from El Puntal
        ("Avenida Juan Carlos I", "Zeneta"),
        ("Camino Tiñosa", "San José de la Vega"),  # nearer to Los Dolores
    ],
)
def test_a_street_on_the_edge_of_its_district_stays(street, district):
    known = {"El Puntal", "Los Dolores", "San José de la Vega", "Zeneta", "Cabezo de Torres"}
    tagged = [
        {**e, "tags": {**e["tags"], "place": "suburb"}}
        if e["type"] == "node" and e["tags"]["name"] in known
        else e
        for e in WEEKS
    ]
    assert centres(Announced(street, district), *tagged)


# ---- one street, or two of one name -----------------------------------------------


def test_a_street_split_by_a_roundabout_or_a_junction_is_one_street():
    pieces = [
        way(1, "Calle Mayor", at(0, 0), at(0, 400)),
        way(2, "Calle Mayor", at(0, 480), at(0, 800)),  # past a roundabout
        way(3, "Calle Mayor", at(0, 1030), at(0, 1300)),  # past a wide junction, 230 m
        way(4, "Calle Mayor", at(25, 0), at(25, 400)),  # the other carriageway
    ]
    found = centres(HERE, AQUI, *pieces)
    for east in (0, 400, 800, 1030, 1300):
        assert near(found, at(0, east), 150)


def test_a_namesake_past_the_gap_is_another_street():
    own = way(1, "Calle Mayor", at(0, 0), at(0, 400))
    other = way(2, "Calle Mayor", at(0, 700), at(0, 1100))  # 300 m on
    found = centres(HERE, AQUI, own, other)
    assert near(found, at(0, 400), 150) and not near(found, at(0, 1100), 400)


def test_a_long_road_past_the_district_is_clipped():
    # 10 km of ring road, 300 m from the district at its nearest
    ring = [
        way(n, "Ronda Sur", at(300, e), at(300, e + 1000))
        for n, e in enumerate(range(-5000, 5000, 1000), 1)
    ]
    found = centres(Announced("Ronda Sur", "Aquí"), AQUI, *ring)
    assert all(distance_m(c, O) <= 300 + CLIP_M + 1 for c in found)
    assert near(found, at(300, 1700), 200) and near(found, at(300, -1700), 200)


def test_a_road_known_by_its_number_is_one_road_in_pieces():
    pieces = [
        way(1, "", at(0, 0), at(0, 300), ref="MU-30", highway="service"),
        way(2, "", at(0, 900), at(0, 1200), ref="MU-30", highway="service"),
    ]
    found = centres(Announced("Auxiliar MU-30", "Aquí"), AQUI, *pieces)
    assert near(found, at(0, 0), 150) and near(found, at(0, 1200), 150)


def test_a_far_street_counts_unless_it_is_another_districts():
    far = way(1, "Calle Mayor", at(2000, 0), at(2000, 300))
    alla = node("Allá", at(2100, 150), "suburb")
    assert centres(HERE, AQUI, far)  # nobody else's
    assert centres(HERE, AQUI, far, alla) == []
    # a neighbourhood named after the street, or on it, is no other district
    assert centres(HERE, AQUI, far, node("Calle Mayor", at(2000, 100), "neighbourhood"))
    # the same place under its long name is not another one
    assert centres(HERE, AQUI, far, node("Aquí de Arriba", at(2100, 150), "suburb"))
    # a street close to its district is its own, whatever is beside it
    close = way(2, "Calle Mayor", at(900, 0), at(900, 300))
    assert centres(HERE, AQUI, close, node("Allá", at(900, 150), "suburb"))
    # announced in the whole town: its districts are part of it
    assert centres(HERE, node("Aquí", O, "city"), far, alla)


def test_a_wrong_district_street_leaves_room_for_the_mapped_type():
    # "Avenida de las Palmeras" of El Palmar, 3.8 km off, hid the "Vereda" of the name
    item = Announced("Avenida de las Palmeras", "Aquí")
    theirs = way(1, "Avenida de las Palmeras", at(3800, 0), at(3800, 80))
    ours = way(2, "Vereda de las Palmeras", at(0, 500), at(0, 900))
    found = centres(item, AQUI, node("Allá", at(4000, 0), "suburb"), theirs, ours)
    assert found and not near(found, at(3800, 0), 1000)


def test_a_street_with_no_district_is_placed_only_if_there_is_one():
    item = Announced("Calle Mayor", None)
    one = [
        way(1, "Calle Mayor", at(0, 0), at(0, 300)),
        way(2, "Calle Mayor", at(0, 700), at(0, 900)),
    ]
    assert near(centres(item, *one), at(0, 900), 150)
    assert centres(item, *one, way(3, "Calle Mayor", at(3000, 0), at(3000, 300))) == []


def test_connected_chains_and_separates():
    a, b, c, d = ([[at(0, e), at(0, e + 100)]] for e in (0, 300, 600, 1500))
    assert connected([a, c, b, d], 210) == [[0, 1, 2], [3]]  # a and c meet through b
    assert connected([a, b, c, d], 190) == [[0], [1], [2], [3]]
    assert connected([a, []], 200) == [[0], [1]]
    assert connected([], 200) == []


# ---- which place a name is --------------------------------------------------------


def test_a_locality_of_the_same_name_is_not_the_district():
    # La Arboleja: a suburb, and two localities 10 and 20 km away
    elsewhere = node("Aquí", at(12_000, 0), "locality")
    theirs = way(1, "Calle Mayor", at(12_000, 0), at(12_000, 300))
    ours = way(2, "Calle Mayor", at(400, 0), at(400, 300))
    found = centres(HERE, AQUI, elsewhere, theirs, ours)
    assert found and all(distance_m(c, O) < 1000 for c in found)
    query = ways_query([HERE], json.dumps({"elements": [AQUI, elsewhere]}).encode(), murcia.BBOX)
    assert query.count("(around:") == 1


def test_part_of_a_name_takes_one_place_never_several():
    street = way(1, "Calle Mayor", at(0, 0), at(0, 300))
    item = Announced("Calle Mayor", "Los Martínez")
    puerto = node("Los Martínez del Puerto", O, "suburb")
    assert centres(item, puerto, street)
    # the suburb, not a locality; two suburbs: nothing says which
    farm = node("Los Martínez Altos", at(9000, 0), "locality")
    far = way(2, "Calle Mayor", at(9000, 0), at(9000, 300))
    assert not near(centres(item, puerto, farm, street, far), at(9000, 0), 1000)
    assert centres(item, puerto, node("Los Martínez del Río", at(9000, 0), "suburb"), street) == []


def test_the_places_query_asks_for_the_other_districts_too():
    assert '["place"~"^(city|suburb|town|village)$"]' in places_query([MAYOR], murcia.BBOX)
    assert "suburb" not in places_query([Announced("Calle Mayor", None)], murcia.BBOX)


# ---- the geocoders ----------------------------------------------------------------


def candidate(where, *line):
    return {"name": "CALLE MAYOR", "where": where, "lines": [list(line)]}


def test_a_geocoded_namesake_must_name_the_district():
    one = candidate("Calle Mayor, Puente Tocinos, Murcia", at(1500, 0), at(1500, 300))
    two = candidate("Calle Mayor, Patiño, Murcia", at(-1800, 0), at(-1800, 300))
    ours = candidate("CALLE MAYOR, Aquí (Murcia)", at(0, 2000), at(0, 2300))
    assert choose("Calle Mayor", "Aquí", [O], [one, two]) is None
    assert choose("Calle Mayor", "Aquí", [O], [one, two, ours])["lines"] == ours["lines"]
    # the only street of the name, or one in the district, needs no address
    assert choose("Calle Mayor", "Aquí", [O], [one])["lines"] == one["lines"]
    close = candidate("Calle Mayor, Murcia", at(0, 0), at(0, 300))
    assert choose("Calle Mayor", "Aquí", [O], [one, close])["lines"] == close["lines"]


def test_the_pieces_of_a_geocoded_street_chain():
    # Nominatim answers way by way: the third is 900 m from the first
    ways = [candidate("Murcia", at(0, e), at(0, e + 400)) for e in (0, 450, 900, 1350)]
    assert len(choose("Calle Mayor", "Aquí", [O], ways)["lines"]) == 4
    assert len(choose("Calle Mayor", None, [], ways)["lines"]) == 4
    far = candidate("Murcia", at(4000, 0), at(4000, 300))
    assert len(choose("Calle Mayor", "Aquí", [O], [*ways, far])["lines"]) == 4
    assert choose("Calle Mayor", None, [], [*ways, far]) is None


def test_a_geocoded_line_at_another_district_is_not_drawn():
    class Geo:
        def street(self, street, district, anchors):
            return Found([[at(2000, 0), at(2000, 300)]], "cartociudad", "CALLE MAYOR")

    assert centres(HERE, AQUI, geocoder=Geo())
    assert centres(HERE, AQUI, node("Allá", at(2100, 150), "suburb"), geocoder=Geo()) == []


def test_numbered_road_keeps_separate_geocoder_records():
    p1 = {"name": "MU-30", "where": "Murcia", "lines": [[at(0, 0), at(0, 300)]]}
    p2 = {"name": "MU-30", "where": "Murcia", "lines": [[at(0, 900), at(0, 1200)]]}
    assert len(choose("MU-30", "Aquí", [O], [p1, p2])["lines"]) == 2
    assert len(choose("MU-30", None, [], [p1, p2])["lines"]) == 2


# ---- León -------------------------------------------------------------------------


def test_leon_keeps_both_stretches_of_a_street_it_knows_is_one():
    # Avenida de Asturias: the stretch between them has another name in OSM
    street_map = leon.StreetMap((FIX / "leon_overpass.json").read_bytes())
    found = street_map.find(Announced("Avenida de Asturias", None))
    lines = [[[(g["lat"], g["lon"]) for g in w["geometry"]]] for w in found.ways]
    assert len(connected(lines, leon.GAP_M)) > 1
    circles = street_map.centres(found, 200)
    assert all(near(circles, line[0][0], 200) for line in lines)


def test_murcia_one_street_keeps_split_pieces_of_named_arterials():
    # Senda de Granada is mapped in two pieces > CLUSTER_GAP_M apart near Churra;
    # ONE_STREET keeps both pieces inside CLIP_M without merging Calle Mayor namesakes.
    from datetime import date

    from radares_anunciados.sources import murcia

    churra = node("Churra", O, "suburb")
    part_a = way(1, "Senda de Granada", at(0, 0), at(0, 300))
    part_b = way(2, "Senda de Granada", at(0, 800), at(0, 1100))
    payload = json.dumps({"elements": [churra, part_a, part_b]}).encode()
    item = Announced("Senda de Granada", "Churra")
    radars = murcia.to_radars([item], payload, date(2026, 12, 21), 150, None)
    pts = [(r.lat, r.lon) for r in radars]
    assert near(pts, at(0, 150), 200)
    assert near(pts, at(0, 950), 200)

    # Street type is part of the key: Calle Norte does not match Costera Norte.
    calle_a = way(3, "Calle Norte", at(0, 0), at(0, 300))
    calle_b = way(4, "Calle Norte", at(0, 800), at(0, 1100))
    payload2 = json.dumps({"elements": [churra, calle_a, calle_b]}).encode()
    radars2 = murcia.to_radars(
        [Announced("Calle Norte", "Churra")], payload2, date(2026, 12, 21), 150, None
    )
    pts2 = [(r.lat, r.lon) for r in radars2]
    assert near(pts2, at(0, 150), 200)
    assert not near(pts2, at(0, 950), 200)
