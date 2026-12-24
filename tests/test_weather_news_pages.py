"""The Weather and News pages: complete, quick to reopen, and never past the news plan's daily limit."""
import pytest

from ghost_server import news_feed, store, weather_page

F = {"current": {"time": "2026-12-25T09:15", "temperature_2m": 21.6, "apparent_temperature": 20.2, "weather_code": 2, "is_day": 1,
                 "relative_humidity_2m": 55, "wind_speed_10m": 18.4, "wind_direction_10m": 200, "visibility": 24140, "precipitation": 0},
     "hourly": {"time": ["2026-12-25T08:00", "2026-12-25T09:00", "2026-12-25T10:00"], "temperature_2m": [19, 21, 23],
                "weather_code": [1, 2, 61], "is_day": [1, 1, 1], "precipitation_probability": [0, 5, 60], "precipitation": [0, 0, 1.26]},
     "daily": {"time": ["2026-12-25", "2026-12-26"], "weather_code": [61, 0], "temperature_2m_min": [12.4, 11], "temperature_2m_max": [27.5, None],
               "sunrise": ["2026-12-25T05:56"], "sunset": ["2026-12-25T20:42"], "precipitation_sum": [3.4]}}


def test_hours_start_now_and_missing_figures_are_left_out():
    w = weather_page.shape(F, {"current": {"us_aqi": 31.2, "pm2_5": None}})
    assert [h["time"][-5:] for h in w["hours"]] == ["09:00", "10:00"]
    assert w["hours"][1]["mm"] == 1.3 and "uv" not in w["hours"][1]
    assert w["now"]["wind_dir"] == "S" and w["now"]["visibility_km"] == 24 and "pressure" not in w["now"]
    assert len(w["days"]) == 1 and w["days"][0]["sunset"] == "20:42" and w["days"][0]["mm"] == 3.4      # no high, no row
    assert w["air"] == {"aqi": 31}
    assert weather_page.shape({}) == {"now": {"desc": "mixed", "is_day": True}, "hours": [], "days": [], "air": {}}


@pytest.fixture
def news(monkeypatch):
    values, calls = {"gnews_api_key": "k", "news_country": "Australia", "city": "Melbourne"}, []
    monkeypatch.setattr(store, "get", lambda k, default=None: values.get(k, default))
    monkeypatch.setattr(news_feed, "_sections", {}); monkeypatch.setattr(news_feed, "_used", [])
    monkeypatch.setattr(news_feed, "top_headlines", lambda c, n: calls.append(c) or [{"title": c, "url": "https://x.test"}])
    from ghost_server.tools import web
    monkeypatch.setattr(web, "ddg_news", lambda q, n: calls.append(q) or [
        {"title": "Found", "url": "https://y.test", "source": "Y", "body": "b"}, {"title": "Bad", "url": "javascript:x"}])
    return values, calls


def test_a_section_is_fetched_once_and_local_comes_from_search(news):
    _, calls = news
    assert news_feed.section("sport")["stories"][0]["title"] == "sports" and news_feed.section("sport")["title"] == "Sport"
    assert calls == ["sports"]
    assert [s["title"] for s in news_feed.section("local")["stories"]] == ["Found"] and calls[-1] == "Melbourne news"
    assert news_feed.section("<script>")["section"] == "top"


def test_the_daily_limit_is_kept(news, monkeypatch):
    _, calls = news
    import time
    monkeypatch.setattr(news_feed, "_used", [time.time()] * news_feed.A_DAY)
    assert news_feed.section("world")["stories"][0]["title"] == "Found" and "world" not in calls


def test_an_old_copy_beats_an_empty_page(news, monkeypatch):
    news_feed.section("health")
    at, rows = news_feed._sections["health"]
    news_feed._sections["health"] = (at - 9999, rows)
    monkeypatch.setattr(news_feed, "top_headlines", lambda c, n: [])
    monkeypatch.setattr(news_feed, "_searched", lambda s: [])
    assert news_feed.section("health")["stories"] == rows
