import pytest

from radares_anunciados import osm_limits
from radares_anunciados.geo import densify, distance_m


@pytest.fixture(autouse=True)
def no_speed_limit_queries(monkeypatch):
    """Every collect runs the OSM speed-limit lookup (``speed.LOOKUPS``). In a
    test it finds no network and leaves the limits unknown, as a failed query
    does; tests of the lookup give it fixtures instead."""

    def offline(points):
        raise OSError("tests never touch the network")

    monkeypatch.setattr(osm_limits, "_ask", offline)


@pytest.fixture(autouse=True)
def no_geocoder_requests(monkeypatch, tmp_path):
    """A street the map search misses is asked of CartoCiudad and Nominatim
    (``geocode``). In a test it finds no network and stays unplaced, as when the
    geocoders are down; tests of the geocoders give them fixtures instead."""
    from radares_anunciados import geocode

    def offline(self, provider, url, params):
        raise OSError("tests never touch the network")

    monkeypatch.setattr(geocode.Geocoder, "_get", offline)
    # the answers go to the test's own cache folder, never ~/.cache; a test that
    # sets RADARES_CACHE itself moves them there, through the real Geocoder._path
    monkeypatch.setenv("RADARES_CACHE", str(tmp_path / "cache"))


def assert_streets_have_roads(radars):
    """Every circle carries its street's id and road, and lies on that road."""
    by_street = {}
    for r in radars:
        assert r.id.rpartition("-")[0] == r.street and r.lines
        by_street.setdefault(r.street, []).append(r)
    for circles in by_street.values():
        assert len({(r.name, r.lines) for r in circles}) == 1
        dense = [p for part in circles[0].lines for p in densify(list(part), 10)]
        assert all(len(part) > 1 for part in circles[0].lines)
        for r in circles:
            assert min(distance_m((r.lat, r.lon), p) for p in dense) <= 12  # 5 m, a 10 m step
        # and the road is only what the circles cover, not the whole street
        for p in dense:
            assert min(distance_m(p, (r.lat, r.lon)) for r in circles) <= r.radius_m + 20
    return by_street
