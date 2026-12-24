import httpx
import pytest

from ghost_server.weather_location import resolve_weather_location


RICHMOND = {"name": "Richmond", "admin1": "Victoria", "country": "Australia", "country_code": "AU",
           "latitude": -36.87742, "longitude": 145.12607, "timezone": "Australia/Melbourne"}


def mock_locations(monkeypatch, results):
    calls = []
    def get(url, **kwargs):
        calls.append((url, kwargs))
        return httpx.Response(200, request=httpx.Request("GET", url), json={"results": results})
    monkeypatch.setattr(httpx, "get", get)
    return calls


@pytest.mark.parametrize("city", ["Richmond, Victoria, Australia", "Richmond, VIC, AU",
                                     " Richmond , victoria , australia ", "Richmond, VIC", "Richmond, Victoria"])
def test_country_and_state_are_honoured_even_when_wrong_place_is_first(monkeypatch, city):
    usa = dict(RICHMOND, admin1="Pennsylvania", country="United States", country_code="US")
    nsw = dict(RICHMOND, admin1="New South Wales")
    calls = mock_locations(monkeypatch, [usa, nsw, RICHMOND])
    assert resolve_weather_location(city) == RICHMOND
    assert calls[0][1]["params"]["countryCode"] == "AU"
    assert calls[0][1]["params"]["name"].casefold() == "richmond, victoria"


@pytest.mark.parametrize("city", ["Richmond, Australia", "Richmond, AU"])
def test_country_only_qualifier(monkeypatch, city):
    mock_locations(monkeypatch, [dict(RICHMOND, country="United Kingdom", country_code="GB"), RICHMOND])
    assert resolve_weather_location(city) == RICHMOND


@pytest.mark.parametrize("bad", [dict(RICHMOND, country_code="US"), dict(RICHMOND, admin1="New South Wales"),
                                  dict(RICHMOND, name="Richmond Heights"), dict(RICHMOND, latitude="nan")])
def test_no_match_does_not_fall_back_to_another_location(monkeypatch, bad):
    mock_locations(monkeypatch, [bad])
    assert resolve_weather_location("Richmond, Victoria, Australia") is None


def test_plain_city_compatibility(monkeypatch):
    # Preserve the provider's traditional first result for an unqualified query.
    first = dict(RICHMOND, name="Melbourne")
    mock_locations(monkeypatch, [first])
    assert resolve_weather_location("Melbourne") == first


@pytest.mark.parametrize("city", ["", "Richmond,,Australia", "Richmond, Victoria, Australia, nowhere"])
def test_invalid_qualified_input_does_not_issue_a_broader_search(monkeypatch, city):
    calls = mock_locations(monkeypatch, [RICHMOND])
    assert resolve_weather_location(city) is None
    assert calls == []


def test_dashboard_and_spoken_weather_use_the_same_verified_coordinates(monkeypatch):
    from ghost_server import dashboard
    from ghost_server.tools.web import weather_text
    calls = []
    def get(url, **kwargs):
        if "geocoding" in url:
            data = {"results": [dict(RICHMOND, country_code="US"), RICHMOND]}
        else:
            params = kwargs["params"]
            calls.append((params["latitude"], params["longitude"]))
            data = {"current": {"temperature_2m": 15, "weather_code": 3}, "daily": {
                "time": ["2026-11-14"], "weather_code": [3], "temperature_2m_min": [10],
                "temperature_2m_max": [18], "precipitation_probability_max": [50]}}
        return httpx.Response(200, request=httpx.Request("GET", url), json=data)
    monkeypatch.setattr(httpx, "get", get)
    city = "Richmond, Victoria, Australia"
    data = dashboard.weather_data(city)
    assert data["city"] == "Richmond" and data["region"] == "Victoria" and data["country"] == "Australia"
    assert "Richmond, Victoria, Australia" in weather_text(city)
    assert calls == [(RICHMOND["latitude"], RICHMOND["longitude"])] * 2


def test_wrong_state_never_reaches_forecast(monkeypatch):
    from ghost_server import dashboard
    calls = mock_locations(monkeypatch, [dict(RICHMOND, admin1="Queensland")])
    assert dashboard.weather_data("Richmond, Victoria, Australia") is None
    assert len(calls) == 1


def test_a_bare_town_name_means_the_one_near_home(monkeypatch):
    """'Richmond' on its own is the Richmond at home, not Richmond-upon-Thames or Richmond PA."""
    from ghost_server import store
    settings = {"news_country": "Australia", "fire_home": "-36.88, 145.13"}
    monkeypatch.setattr(store, "get", lambda k, d=None: settings.get(k, d))
    thames = dict(RICHMOND, name="Richmond-upon-Thames", admin1="England", country="United Kingdom",
                  country_code="GB", latitude=51.4, longitude=-0.4)
    usa = dict(RICHMOND, admin1="Pennsylvania", country="United States", country_code="US",
               latitude=40.86, longitude=-76.79)
    far_au = dict(RICHMOND, admin1="Queensland", latitude=-27.0, longitude=153.0)
    mock_locations(monkeypatch, [thames, usa, far_au, RICHMOND])
    assert resolve_weather_location("Richmond") == RICHMOND


def test_weather_says_humidity_wind_and_uv(monkeypatch):
    from ghost_server.tools import web
    monkeypatch.setattr("ghost_server.weather_location.resolve_weather_location", lambda c: RICHMOND)
    forecast = {"current": {"temperature_2m": 22.4, "weather_code": 1, "apparent_temperature": 21.2,
                            "relative_humidity_2m": 58, "wind_speed_10m": 14, "wind_gusts_10m": 30},
                "daily": {"temperature_2m_min": [12, 11], "temperature_2m_max": [24, 20],
                          "precipitation_probability_max": [10, 40], "weather_code": [1, 61], "uv_index_max": [9.4, 6]}}
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(200, request=httpx.Request("GET", url), json=forecast))
    out = web.weather_text("Richmond")
    assert "humidity 58%" in out and "feels like 21°" in out and "wind 14 km/h gusting 30" in out and "UV up to 9" in out


def test_weather_follows_your_phone_when_you_are_away(monkeypatch, tmp_path):
    from ghost_server import store, tracking
    from ghost_server.tools import Ctx, web
    store.init(tmp_path / "w.db")
    store.put("tracking_enabled", True); store.put("ha_token", "t")
    store.x("INSERT INTO devices (id, name, kind, key_hash, created_at) VALUES ('p1','Alex Phone','phone','k',0)")
    store.x("INSERT INTO devices (id, name, kind, key_hash, created_at) VALUES ('t1','Kitchen Tablet','tablet','k2',0)")
    pos = {"lat": -36.76, "lon": 144.68}            # Bendigo, ~110 km from home
    states = lambda: [{"entity_id": "zone.home", "state": "0", "attributes": {"latitude": -36.88, "longitude": 145.13}},
                      {"entity_id": "person.alex", "state": "not_home",
                       "attributes": {"friendly_name": "Alex", "latitude": pos["lat"], "longitude": pos["lon"]}}]
    monkeypatch.setattr(tracking, "_ha", lambda *a, **k: type("R", (), {"json": staticmethod(states)})())
    monkeypatch.setattr(tracking, "place_name", lambda lat, lon: "Pall Mall, Bendigo")
    asked = []
    monkeypatch.setattr(web, "weather_text", lambda city, loc=None: asked.append((city, loc)) or "ok")
    web.weather({}, Ctx(device_id="p1"))
    assert asked[-1][1]["name"] == "Bendigo" and asked[-1][1]["latitude"] == -36.76
    web.weather({}, Ctx(device_id="t1"))                          # the kitchen tablet: home
    assert asked[-1][1] is None
    pos.update(lat=-36.87, lon=145.12)                            # back home
    web.weather({}, Ctx(device_id="p1"))
    assert asked[-1][1] is None
    web.weather({"city": "here"}, Ctx(device_id="p1"))            # "the weather here" always uses the phone
    assert asked[-1][1]["latitude"] == -36.87
    web.weather({"city": "Paris, France"}, Ctx(device_id="p1"))
    assert asked[-1] == ("Paris, France", None)
