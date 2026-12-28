"""Showing a place on the map."""
import httpx
import pytest
from fastapi.testclient import TestClient

from ghost_server import family, places, tracking
from ghost_server.tools import TOOLS, Ctx, load
from test_tracking import HOME, ha  # noqa: F401


def row(name, lat, lon, **address):
    return {"name": name, "lat": str(lat), "lon": str(lon), "display_name": f"{name}, Somewhere, Victoria", "address": {"state": "Victoria", **address}}


@pytest.fixture
def world(ha, monkeypatch):  # noqa: F811
    ha.asked, ha.near, ha.far, ha.opened = [], [row("Hardware Shop", -36.95, 145.2, road="High Street", house_number="5", suburb="Newtown"),
                                               row("Hardware Shop", -36.88, 145.13, road="Low Road", suburb="Oldtown")], [row("Eiffel Tower", 48.858, 2.294, city="Paris")], []
    places._cache.clear(); places._found.clear(); monkeypatch.setattr(places.time, "sleep", lambda s: None)

    def web(url, params=None, **kw):
        if "nominatim" in url:
            ha.asked.append(params); got = ha.near if "viewbox" in params else ha.far
        elif "osrm" in url:
            got = {"routes": [{"duration": 600, "distance": 9000, "geometry": {"coordinates": [[145.1, -36.8], [145.2, -36.9]]}}]}
        else:
            raise AssertionError(url)
        return httpx.Response(200, json=got, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", web)
    from ghost_server.tools import location
    monkeypatch.setattr(location, "_show", lambda path, title, want, ctx: ha.opened.append((path, title)) or " The live map is open on Tablet.")
    load()
    ha.ask = lambda p: TOOLS["show_place"].handler({"place": p}, Ctx(device_name="Tablet"))
    return ha


def test_a_shop_opens_the_nearest_one_with_the_others(world):
    out = world.ask("the Hardware Shop on a map")
    assert out.startswith("Hardware Shop, Low Road, Oldtown, Victoria") and "5 High Street" in out and "The map is open on Tablet" in out
    (path, title), = world.opened; assert path.startswith("/family/") and title == "Hardware Shop"
    q = world.asked[0]; assert q["q"] == "Hardware Shop" and str(HOME[0]) not in q["viewbox"] and str(HOME[1]) not in q["viewbox"]


def test_somewhere_far_away_is_found_too(world):
    world.near = []; assert "Eiffel Tower, Paris" in world.ask("Eiffel Tower") and ["viewbox" in q for q in world.asked] == [True, True, False]


def test_the_nearest_of_a_kind(world):
    world.ask("the nearest petrol station"); assert world.asked[0]["q"] == "[fuel]"


def test_a_saved_place_needs_no_search(world):
    assert world.ask("work").startswith("Work") and world.asked == []


def test_nothing_opens_when_it_isnt_found_or_the_search_is_down(world, monkeypatch):
    world.near = world.far = []; assert "couldn't find" in world.ask("Nowhereville") and world.opened == []
    assert "Which place" in world.ask("the map") or "couldn't find" in world.ask("the map")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("x"))); assert "didn't answer" in world.ask("Another Shop") and world.opened == []


def test_the_link_shows_places_and_never_people(world):
    from ghost_server.app import app
    world.ask("Hardware Shop"); path = world.opened[0][0]; c = TestClient(app)
    page = c.get(path); assert page.status_code == 200 and "Directions" in page.text and "__TOKEN__" not in page.text and "maplibre" in page.text
    assert [p["where"] for p in c.get(path + "/places").json()["places"]][0].startswith("Low Road")
    d = c.get(path + "/drive?n=0").json(); assert d["min"] == 10 and d["km"] == 9.0
    assert c.get(path + "/drive?n=9").json() == {"ok": False}
    assert c.get(path + "/live").status_code == 410 and c.get(path + "/route?frm=zone.home&to=person.alex").status_code == 410
    people = "/family/" + tracking.issue(family.EVERYONE); assert c.get(people + "/places").status_code == 410
    tracking._links.clear(); assert c.get(path).status_code == 410 and c.get(path + "/places").status_code == 410


def test_a_strange_answer_is_left_out(world):
    world.near = [{"lat": "x"}, row("Out", 999, 1), row("Good", -36.9, 145.1)]; assert world.ask("something").startswith("Good")
