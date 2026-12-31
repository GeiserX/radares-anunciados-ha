"""Turn "street, district" pairs from a police list into circles on the map.

Two Overpass queries: first each district (a place node or a district
boundary), then, within ``NEAR_M`` of each district, every way whose name ends
like its announced street. Names are then compared on a folded key, so the press's "Avenida
Juan de Borbón" matches OSM's "Avenida Don Juan de Borbón".

Common names repeat: Murcia has a dozen "Avenida Juan Carlos I" and a "Calle
Mayor" in most districts. So only the stretch of street near the district is
kept (a ring road announced "a su paso por El Puntal" is not the whole ring
road), and only of the one street nearest to it: ways far from each other are
different streets of one name.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, NamedTuple

from .geo import connected, cover, densify, distance_m
from .model import Announced, WeeklyList  # noqa: F401  (sources import them from here)
from .roads.polyline import rounded, simplify

if TYPE_CHECKING:
    from .geocode import Geocoder

NEAR_M = 5000  # a street farther than this from its district is not it
CLIP_M = 1500  # keep the stretch up to this much farther than the nearest point
# Ways of one name this near each other are one street: enough for a roundabout, a
# junction or a dual carriageway. The nearest two "Calle Mayor" of Murcia are 366 m apart.
CLUSTER_GAP_M = 250
# With no district to choose by, the ways must all be one street; a wider gap is
# allowed then, because the answer is that street or none.
UNPLACED_GAP_M = 500
LINE_TOLERANCE_M = 5  # how far a published street line may leave the mapped road
OWN_M = 1000  # a street this near its district is the district's, whatever else is near
RIVAL_RATIO = 4  # beyond it, one this many times nearer to another district is not its own

# OSM ``place`` values. Neighbourhoods are not districts here: Murcia has over 200,
# some named after the very street that crosses them ("Senda de Granada").
_TOWNS = {"city", "town"}
_DISTRICTS = {"village", "suburb"}
_LOCALITIES = {"locality", "isolated_dwelling", "farm", "square"}

STREET_TYPES = {
    "avenida",
    "calle",
    "camino",
    "carretera",
    "carril",
    "paseo",
    "plaza",
    "ronda",
    "travesia",
    "vereda",
    "senda",
    "autovia",
    "costera",
    "glorieta",
    "rambla",
    "calzada",
    "pasaje",
    "callejon",
    "cuesta",
}
# Street types in the co-official languages, as the Spanish type. Catalan,
# Valencian and Galician write the type first ("Carrer Major", "Rúa Nova");
# Basque writes it last ("Miracruz kalea"). OSM often maps the Basque or Catalan
# name where a police list writes the Spanish one.
TYPE_FIRST = {
    "carrer": "calle",
    "avinguda": "avenida",
    "passeig": "paseo",
    "placa": "plaza",
    "cami": "camino",
    "travessera": "travesia",
    "travessia": "travesia",
    "rua": "calle",
    "praza": "plaza",
    "estrada": "carretera",
    "camino": "camino",
}
TYPE_LAST = {
    "kalea": "calle",
    "etorbidea": "avenida",
    "hiribidea": "avenida",
    "pasealekua": "paseo",
    "zumarkalea": "paseo",
    "plaza": "plaza",
    "enparantza": "plaza",
    "errepidea": "carretera",
    "bidea": "camino",
    "galtzada": "calzada",
}
# Words a list may drop or add without naming another street ("Mota del
# Reguerón" is "Mota Reguerón"; CartoCiudad writes "CALZADA ALDAPETA DE").
SMALL_WORDS = {"de", "del", "la", "las", "los", "el", "y", "d", "l", "don", "dona"}
_ROMAN = dict(
    zip(
        [str(n) for n in range(1, 31)],
        "i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx "
        "xxi xxii xxiii xxiv xxv xxvi xxvii xxviii xxix xxx".split(),
        strict=True,
    )
)
# A road number inside a street name: "Auxiliar MU-30", "Carretera Auxiliar A-30".
ROAD_NUMBER = re.compile(r"\b([A-Z]{1,3})\s?-\s?([A-Z]?\d{1,3})\b")
_LEADING = re.compile(r"^((de las|de los|de la|del|de|don|dona|la|las|los|el) )+")
_ACCENTS = {"a": "aá", "e": "eé", "i": "ií", "o": "oó", "u": "uúü", "n": "nñ"}


@dataclass(frozen=True)
class Placed:
    """An announced street on the map: circle centres, the speed limit OSM gives
    for most of the stretch (None if untagged), and the radius of the circles."""

    centres: list[tuple[float, float]]
    maxspeed: int | None
    radius_m: float
    # How it was found: "osm" (its name in OpenStreetMap), "osm_fuzzy" (a name
    # written another way), "osm_road" (the road its number names), "cartociudad"
    # or "nominatim" (a geocoder, ``geocode.py``); "" when not found.
    method: str = ""
    # The road the circles cover (``road_lines``); None when not found.
    lines: tuple[tuple[tuple[float, float], ...], ...] | None = None


def road_lines(
    lines: list[list[tuple[float, float]]],
) -> tuple[tuple[tuple[float, float], ...], ...] | None:
    """``lines`` as a radar carries them: each piece simplified and rounded to the
    precision the feed writes. A piece of one point is no road; None if none is left."""
    pieces = (rounded(simplify(line, LINE_TOLERANCE_M)) for line in lines)
    return tuple(tuple(piece) for piece in pieces if len(piece) > 1) or None


def fold(text: str) -> str:
    """Lowercase, no accents, no punctuation, single spaces."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def _kind(words: list[str]) -> tuple[str | None, list[str]]:
    """The street type, in Spanish, and the other words."""
    if words and words[0] in STREET_TYPES:
        return words[0], words[1:]
    if words and words[0] in TYPE_FIRST and len(words) > 1:
        return TYPE_FIRST[words[0]], words[1:]
    if len(words) > 1 and words[-1] in TYPE_LAST:
        return TYPE_LAST[words[-1]], words[:-1]
    return None, words


def street_key(name: str) -> tuple[str | None, str]:
    """('avenida', 'juan de borbon') for 'Avenida Don Juan de Borbón'; ('calle',
    'miracruz') for 'Miracruz kalea'."""
    kind, words = _kind(fold(name).split(" "))
    return kind, _LEADING.sub("", " ".join(words))


def loose_key(name: str) -> tuple[str | None, tuple[str, ...]]:
    """street_key without the small words anywhere and with numbers as roman
    numerals: 'Carril Molino del Batán' and 'Carril Molino Batán' are one key, and
    'Juan Carlos 1' is 'Juan Carlos I'."""
    kind, words = _kind(fold(name).split(" "))
    return kind, tuple(_ROMAN.get(w, w) for w in words if w and w not in SMALL_WORDS)


def similarity(written: str, mapped: str) -> float:
    """How alike two street names are, street type aside: 1.0 for the same loose
    key, else the share of characters in common (a typo: 'Loyoa' for 'Loyola').
    Names whose numbers differ ('Juan XXIII', 'Juan XXII') are never alike."""
    a, b = loose_key(written)[1], loose_key(mapped)[1]
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    numerals = set(_ROMAN.values())
    if {w for w in a if w in numerals} != {w for w in b if w in numerals}:
        return 0.0
    return SequenceMatcher(None, " ".join(a), " ".join(b)).ratio()


_PLACE_STOPWORDS = {"y", "de", "del", "la", "las", "los", "el"}


def place_words(name: str) -> frozenset[str]:
    """{'santiago', 'zaraiche'} for both 'Santiago y Zaraiche' and 'Santiago Zaraiche'."""
    return frozenset(w for w in fold(name).split(" ") if w and w not in _PLACE_STOPWORDS)


class District(NamedTuple):
    """A name on the map: what kind of place it is, and its points."""

    rank: int  # 0 a town or suburb, 1 a neighbourhood or a boundary, 2 a mere locality
    points: list[tuple[float, float]]


def _anchors(place: str, places: dict[str, District]) -> list[tuple[float, float]]:
    """Points of the district. An exact name wins; otherwise the district whose
    name holds all the announced words ('Los Martinez' finds 'Los Martínez del
    Puerto'): the most important, then the one with fewest words more. Two
    different names that tie give no points: nothing says which one it is."""
    exact = places.get(fold(place))
    if exact:
        return exact.points
    wanted = place_words(place)
    holding = [
        ((d.rank, len(place_words(name))), place_words(name), d)
        for name, d in places.items()
        if wanted and wanted <= place_words(name)
    ]
    best = min((h[0] for h in holding), default=None)
    top = [h for h in holding if h[0] == best]
    if len({words for _, words, _ in top}) != 1:
        return []
    return [p for _, _, d in top for p in d.points]


def _regex(text: str) -> str:
    out = ""
    for ch in fold(text):
        out += f"[{_ACCENTS[ch]}]" if ch in _ACCENTS else (ch if ch.isalnum() or ch == " " else ".")
    return out


_SEP = "[ '.-]+"
_SMALL_RE = "|".join(sorted(SMALL_WORDS - {"dona"}) + ["do[nñ]a"])
_LAST_RE = "|".join(sorted(TYPE_LAST))


def name_regex(street: str) -> str:
    """An Overpass regex for a mapped name ending like ``street``, with or
    without small words between its words ("Molino Batán" finds "Carril Molino
    del Batán"), and with a Basque street type after it ("Miracruz kalea")."""
    words = loose_key(street)[1]
    numerals = {v: k for k, v in _ROMAN.items()}
    parts = [f"({_regex(w)}|{numerals[w]})" if w in numerals else _regex(w) for w in words]
    between = f"{_SEP}(({_SMALL_RE}){_SEP})*"
    return between.join(parts) + f"({_SEP}({_LAST_RE}))?$"


def road_number(street: str) -> str | None:
    """'MU-30' for 'Auxiliar MU-30': a road named by its number."""
    m = ROAD_NUMBER.search(street)
    return f"{m.group(1)}-{m.group(2)}" if m else None


def places_query(items: list[Announced], bbox: tuple[float, float, float, float]) -> str:
    """Step 1: every district named in the list (cheap: few elements carry place=*),
    and the other towns and districts, to tell when a street is theirs."""
    south, west, north, east = bbox
    # Loose on purpose (the district's longest word, anywhere in the name):
    # the press writes "Santiago Zaraiche" for OSM's "Santiago y Zaraiche".
    # ``_anchors`` does the exact comparison afterwards.
    words = sorted(
        {max(place_words(i.place), key=len) for i in items if i.place and place_words(i.place)}
    )
    places = "".join(
        f'node["place"]["name"~"{_regex(w)}",i];'
        f'relation["boundary"="administrative"]["name"~"{_regex(w)}",i];'
        for w in words
    )
    if places:
        places += f'node["place"~"^({"|".join(sorted(_TOWNS | _DISTRICTS))})$"]["name"];'
    return f"[out:json][timeout:90][bbox:{south},{west},{north},{east}];({places});out center;"


def ways_query(
    items: list[Announced], places_json: bytes, bbox: tuple[float, float, float, float]
) -> str:
    """Step 2: each street, searched only within ``NEAR_M`` of its district.

    A name regex over every way in the municipality is what makes Overpass
    time out (504); around a few points it answers in seconds.
    """
    south, west, north, east = bbox
    places = _places(json.loads(places_json).get("elements", []))
    parts = []
    for item in items:
        filters = [f'["name"~"{name_regex(item.street)}",i]'] if loose_key(item.street)[1] else []
        road = road_number(item.street)
        if road:  # "Auxiliar MU-30": the road it runs along
            filters.append(f'["ref"~"(^|;) *{road}( *;|$)"]')
        for f in filters:
            if not item.place:
                parts.append(f'way["highway"]{f}({south},{west},{north},{east});')
                continue
            for lat, lon in sorted(set(_anchors(item.place, places))):
                parts.append(f'way["highway"]{f}(around:{NEAR_M},{lat:.6f},{lon:.6f});')
    return f"[out:json][timeout:90];({''.join(parts)});out geom;"


def _places(elements: list[dict]) -> dict[str, District]:
    """Every place by its folded name. A name used twice keeps its most important
    place and what lies within ``NEAR_M`` of it (the boundary's centre): La
    Arboleja is a suburb of Murcia and also two localities 10 and 20 km away, and
    the centre of Murcia's boundary is in the country, 8 km from the city."""
    found: dict[str, list[tuple[int, tuple[float, float]]]] = {}
    for el in elements:
        tags = el.get("tags", {})
        if el["type"] == "node":
            kind = tags.get("place")
            rank = 0 if kind in _DISTRICTS | _TOWNS else 2 if kind in _LOCALITIES else 1
            point = (el["lat"], el["lon"])
        elif el["type"] == "relation" and "center" in el:
            rank, point = 1, (el["center"]["lat"], el["center"]["lon"])
        else:
            continue
        found.setdefault(fold(tags.get("name", "")), []).append((rank, point))
    places = {}
    for name, ranked in found.items():
        top = min(rank for rank, _ in ranked)
        heads = [p for rank, p in ranked if rank == top]
        points = [p for _, p in ranked if any(distance_m(p, h) <= NEAR_M for h in heads)]
        places[name] = District(top, points)
    return places


Line = list[tuple[float, float]]
# The OSM highway values of a road beside a numbered one: its service road, its slip roads.
_SIDE_ROAD = re.compile(r"service|unclassified|.+_link")
Way = tuple[Line, int | None]  # points and the way's maxspeed


def maxspeed_kmh(tag: str | None) -> int | None:
    """km/h from an OSM ``maxspeed`` value: "50" and "50 km/h" give 50; "30 mph",
    "ES:urban", "none" and "30;50" give None (not a single limit we can trust)."""
    if not tag:
        return None
    match = re.fullmatch(r"\s*(\d{1,3})\s*(km/h|kmh|kph)?\s*", tag)
    return int(match.group(1)) if match and int(match.group(1)) > 0 else None


def _near(
    ways: list[Way],
    anchors: list[tuple[float, float]],
    rivals: list[tuple[float, float]] | None = None,
    one_road: bool = False,
) -> list[Way]:
    """The stretch of the street near the district, as runs of points.

    The ways are first split into separate streets (``CLUSTER_GAP_M``), and only
    the one nearest the district is kept: the "Calle Mayor" of the next district
    is another street, however near. Of that street, every point up to ``CLIP_M``
    farther from the district than its nearest point stays, so a ring road is
    not taken whole.

    ``rivals`` are the other districts: when the nearest street lies at one of
    them (``_elsewhere``), OSM does not have the announced one and nothing is
    returned. ``one_road``: the ways carry one road number, so they are one road
    however far apart its pieces are, and it passes many districts.
    """
    if not ways or not anchors:
        return []

    def gap(p: tuple[float, float]) -> float:
        return min(distance_m(p, a) for a in anchors)

    dense = [
        [(p, gap(p)) for p in densify(line, 20.0)] for line, _ in ways
    ]  # each point with its distance to the district
    street = list(range(len(ways)))
    if not one_road:
        parts = connected([[line] for line, _ in ways], CLUSTER_GAP_M)
        street = min(parts, key=lambda part: min(d for i in part for _, d in dense[i]))
    best = min(d for i in street for _, d in dense[i])
    if best > NEAR_M:
        return []
    kept = [(p, d) for i in street for p, d in dense[i] if d <= best + CLIP_M]
    if best > OWN_M and not one_road and _elsewhere(kept, rivals or []):
        return []
    runs: list[Way] = []
    for i in street:
        speed = ways[i][1]
        run: Line = []
        for p, d in dense[i]:
            if d <= best + CLIP_M:
                run.append(p)
            elif run:
                runs.append((run, speed))
                run = []
        if run:
            runs.append((run, speed))
    return runs


def _elsewhere(
    stretch: list[tuple[tuple[float, float], float]], rivals: list[tuple[float, float]]
) -> bool:
    """Whether a stretch lies at another district: its points, each given with the
    distance to its own district, are on average over ``RIVAL_RATIO`` times nearer
    to one of ``rivals``.

    Being nearer to another district is not enough: the police announce streets on
    the edge of a district, up to 1.9 km from its place node. Over the published
    feed of 25 Dec 2026 (41 streets) the right streets were at most 3.3 times nearer
    to a neighbour, and the "Calle Mayor" of Barrio del Progreso, 1.3 km from Los
    Dolores, was 5.2 times nearer to its own district."""
    own = sum(d for _, d in stretch)
    return any(sum(distance_m(p, r) for p, _ in stretch) * RIVAL_RATIO < own for r in rivals)


def _rivals(place: str, elements: list[dict]) -> list[tuple[float, float]]:
    """The place nodes of the districts and towns that are not ``place``. None for
    a street announced in a whole town ("Avenida de Alicante, Murcia"): its
    districts are part of it."""
    wanted = place_words(place)
    others = []
    for el in elements:
        tags = el.get("tags", {})
        if el["type"] != "node" or tags.get("place") not in _DISTRICTS | _TOWNS:
            continue
        words = place_words(tags.get("name", ""))
        if words == wanted and tags["place"] in _TOWNS:
            return []
        # "Guadalupe" and "Guadalupe de Maciascoque" are one place; a city's node
        # stands for its centre, which its own districts surround
        if tags["place"] != "city" and not (words <= wanted or wanted <= words):
            others.append((el["lat"], el["lon"]))
    return others


def _limit(runs: list[Way]) -> int | None:
    """The limit on most of the stretch, by points (20 m apart once densified).
    A tie goes to the higher limit, which draws the larger circles."""
    weight: Counter[int] = Counter()
    for line, speed in runs:
        if speed:
            weight[speed] += len(line)
    if not weight:
        return None
    return max(weight, key=lambda s: (weight[s], s))


def place(
    items: list[Announced],
    overpass_json: bytes,
    radius_m: float | Callable[[int | None], float],
    geocoder: Geocoder | None = None,
    one_street: Collection[str] = (),
) -> dict[Announced, Placed]:
    """Each announced street on the map. ``radius_m`` is a number, or a function
    of the street's limit (None when OSM has no single limit for it). A street or
    district not found gets no centres.

    The name as written first; then the same name written another way
    (``loose_key``); then the road a road number names; then, with a
    ``geocoder``, CartoCiudad and Nominatim. Each later step runs only for the
    streets the earlier ones missed."""
    elements = json.loads(overpass_json).get("elements", [])
    places = _places(elements)
    ways: dict[tuple[str | None, str], list[Way]] = {}
    loose: dict[tuple[str | None, tuple[str, ...]], list[Way]] = {}
    roads: dict[str, list[Way]] = {}
    side_roads: dict[str, list[Way]] = {}  # the service roads and slip roads of a road
    seen: set[int] = set()
    for el in elements:
        if el["type"] == "way" and "geometry" in el and el["id"] not in seen:
            seen.add(el["id"])  # two districts' searches can return the same way
            tags = el.get("tags", {})
            line = [(g["lat"], g["lon"]) for g in el["geometry"]]
            way = (line, maxspeed_kmh(tags.get("maxspeed")))
            ways.setdefault(street_key(tags.get("name", "")), []).append(way)
            loose.setdefault(loose_key(tags.get("name", "")), []).append(way)
            for ref in tags.get("ref", "").split(";"):
                if ref.strip():
                    roads.setdefault(ref.strip().replace(" ", ""), []).append(way)
                    if _SIDE_ROAD.fullmatch(tags.get("highway", "")):
                        side_roads.setdefault(ref.strip().replace(" ", ""), []).append(way)

    def runs_of(
        same_type: list[Way], any_type: list[Way], anchors, rivals, one_road: bool
    ) -> list[Way]:
        if anchors is None:
            ways = same_type or any_type
            # several streets of the name and no district to choose by: none
            groups = [[line] for line, _ in ways]
            return ways if one_road or len(connected(groups, UNPLACED_GAP_M)) == 1 else []
        # The press writes "Calle Campillo" for what is mapped as "Carril
        # Campillo": fall back to any street type only if none of the stated
        # type is near the district.
        return _near(same_type, anchors, rivals, one_road) or _near(
            any_type, anchors, rivals, one_road
        )

    one_street_keys = {loose_key(name) for name in one_street if loose_key(name)[1]}
    result: dict[Announced, Placed] = {}
    for item in items:
        # A district we can't find means we can't tell which of the same-named
        # streets it is: better no circle than a dozen wrong ones. None: no district.
        anchors = _anchors(item.place, places) if item.place else None
        rivals = _rivals(item.place, elements) if item.place else []
        # "LE-20", "Auxiliar MU-30", or a named split road in one_street: one road
        road = road_number(item.street)
        one_road = bool(road) or loose_key(item.street) in one_street_keys
        kind, core = street_key(item.street)
        same = [w for (k, c), g in ways.items() if c == core and k == kind for w in g]
        anyt = [w for (k, c), g in ways.items() if c == core for w in g]
        runs, method = runs_of(same, anyt, anchors, rivals, one_road), "osm"
        if not runs:
            lkind, lcore = loose_key(item.street)
            named = [(k, g) for (k, c), g in loose.items() if lcore and c == lcore]
            same = [w for k, g in named if k == lkind for w in g]
            anyt = [w for _, g in named for w in g]
            runs, method = runs_of(same, anyt, anchors, rivals, one_road), "osm_fuzzy"
        limit_known = True
        if not runs and road:
            # "Auxiliar MU-30" is the service road beside the MU-30: its own ways
            # when OSM tags them with the number, else the main road's, but then
            # without the main road's limit (120 would draw motorway-sized circles
            # for a radar on a 50 road): the circles cover the main road too.
            runs, method = runs_of(side_roads.get(road, []), [], anchors, [], True), "osm_road"
            if not runs:
                runs = runs_of(roads.get(road, []), [], anchors, [], True)
                limit_known = False
        if not runs and geocoder is not None:
            if anchors and hasattr(geocoder, "_candidates"):

                def accept(
                    ls: list[Line],
                    a: list[tuple[float, float]] = anchors,
                    r: list[tuple[float, float]] = rivals,
                    n: bool = one_road,
                ) -> bool:
                    return bool(_near([(line, None) for line in ls], a, r, n))

                found = geocoder.street(item.street, item.place, anchors, accept=accept)
            else:
                found = geocoder.street(item.street, item.place, anchors or [])
            if found:
                lines = [(line, None) for line in found.lines]
                runs = _near(lines, anchors, rivals, one_road) if anchors else lines
                method = found.method
        limit = _limit(runs) if limit_known else None
        radius = radius_m(limit) if callable(radius_m) else radius_m
        lines = [line for line, _ in runs]
        centres = cover(lines, radius)
        method = method if centres else ""
        result[item] = Placed(centres, limit, radius, method, road_lines(lines))
    return result


def locate(
    items: list[Announced], overpass_json: bytes, radius_m: float
) -> dict[Announced, list[tuple[float, float]]]:
    """Circle centres per announced street. A street or district not found maps to []."""
    return {item: p.centres for item, p in place(items, overpass_json, radius_m).items()}
