"""Spotify for the house: sign-in (PKCE), refresh, now playing, search, controls, speakers."""
import json
import time
from urllib.parse import parse_qs, urlparse

import pytest

from ghost_server import spotify, store


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body
        self.content = b"" if body is None else json.dumps(body).encode()
        self.text = self.content.decode()

    def json(self):
        return self._body


class FakeSpotify:
    """Records requests; answers from a table of (method, path-prefix) → Resp."""
    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls, self.tokens = [], []

    def post(self, url, data=None, **kw):
        self.tokens.append(data)
        return Resp(200, {"access_token": f"at{len(self.tokens)}", "refresh_token": "rt", "expires_in": 3600})

    def request(self, method, url, headers=None, **kw):
        path = url.replace(spotify.API, "")
        self.calls.append((method, path, kw.get("json"), kw.get("params"), headers["Authorization"]))
        for (m, prefix), resp in self.answers.items():
            if m == method and path.startswith(prefix):
                return resp() if callable(resp) else resp
        return Resp(204)


@pytest.fixture(autouse=True)
def db(tmp_path):
    store.init(tmp_path / "spotify.db")
    spotify._cache.update(at=0, value=None)
    yield


def connect(fake):
    store.put("spotify_client_id", "abc123")
    url = spotify.login_url(spotify.redirect_uri("192.168.80.165"))
    q = parse_qs(urlparse(url).query)
    assert q["code_challenge_method"] == ["S256"] and q["redirect_uri"] == ["https://192.168.80.165:8781/spotify/callback"]
    assert "user-modify-playback-state" in q["scope"][0]
    spotify.finish_login("thecode", q["state"][0], http=fake)
    return q


def test_sign_in_with_pkce_and_refresh():
    fake = FakeSpotify()
    assert not spotify.connected() and spotify.state() == {"connected": False}
    q = connect(fake)
    form = fake.tokens[0]
    assert form["grant_type"] == "authorization_code" and form["client_id"] == "abc123"
    assert form["code_verifier"] and "client_secret" not in form
    assert spotify.connected()
    with pytest.raises(spotify.SpotifyError):          # a state can only be used once
        spotify.finish_login("thecode", q["state"][0], http=fake)
    auth = store.get("spotify_auth")
    store.put("spotify_auth", {**auth, "expires": time.time() - 1})
    spotify.devices(http=fake)
    assert fake.tokens[-1]["grant_type"] == "refresh_token" and fake.calls[-1][4] == "Bearer at2"
    assert "spotify_auth" not in store.all_settings(reveal=True), "the sign-in is never shown or exported"


def test_now_playing_search_and_speakers():
    fake = FakeSpotify({
        ("GET", "/me/player/devices"): Resp(200, {"devices": [
            {"id": "e1", "name": "Kitchen Echo", "type": "Speaker", "is_active": True, "volume_percent": 40},
            {"id": "g1", "name": "Everywhere", "type": "CastAudio", "is_active": False},
            {"id": "t1", "name": "Bedroom Tab", "type": "Tablet", "is_active": False}]}),
        ("GET", "/me/player"): Resp(200, {"is_playing": True, "progress_ms": 61000, "shuffle_state": False,
            "device": {"id": "e1", "name": "Kitchen Echo", "type": "Speaker", "is_active": True, "volume_percent": 40},
            "item": {"type": "track", "uri": "spotify:track:1", "name": "My Happiness", "duration_ms": 276000,
                     "artists": [{"name": "Powderfinger"}],
                     "album": {"name": "Odyssey Number Five", "images": [
                         {"url": "big", "width": 640}, {"url": "mid", "width": 300}, {"url": "small", "width": 64}]}}}),
        ("GET", "/search"): Resp(200, {"tracks": {"items": [{"type": "track", "uri": "spotify:track:1", "name": "My Happiness",
                                                             "artists": [{"name": "Powderfinger"}], "album": {"images": []}}]},
                                       "playlists": {"items": [None, {"type": "playlist", "uri": "spotify:playlist:9", "name": "Chill",
                                                                      "owner": {"display_name": "Adam"}, "images": [{"url": "p"}]}]}}),
    })
    connect(fake)
    st = spotify.state(http=fake)
    assert st["playing"] and st["item"]["title"] == "My Happiness" and st["item"]["subtitle"] == "Powderfinger"
    assert st["item"]["art"] == "mid" and st["device"]["name"] == "Kitchen Echo" and st["progress_ms"] == 61000
    n = len(fake.calls)
    spotify.state(http=fake)
    assert len(fake.calls) == n, "screens polling together share one Spotify call"
    found = spotify.search("  powderfinger  ", http=fake)
    assert found["tracks"][0]["uri"] == "spotify:track:1" and found["playlists"][0]["subtitle"] == "Adam"
    assert fake.calls[-1][3] == {"q": "powderfinger", "type": "track,artist,album,playlist", "limit": 10}
    assert spotify.find_device("the kitchen echo", http=fake)["id"] == "e1"
    assert spotify.find_device("everywhere", http=fake)["id"] == "g1"
    assert spotify.find_device("garage", http=fake) is None


def test_controls_send_the_right_requests():
    fake = FakeSpotify()
    connect(fake)
    spotify.control("play", "spotify:track:1", "e1", http=fake)
    assert fake.calls[-1][:3] == ("PUT", "/me/player/play?device_id=e1", {"uris": ["spotify:track:1"]})
    spotify.control("play", "spotify:album:7", http=fake)
    assert fake.calls[-1][:3] == ("PUT", "/me/player/play", {"context_uri": "spotify:album:7"})
    spotify.control("pause", http=fake)
    assert fake.calls[-1][:2] == ("PUT", "/me/player/pause")
    spotify.control("next", http=fake)
    assert fake.calls[-1][:2] == ("POST", "/me/player/next")
    spotify.control("volume", volume=140, device_id="e1", http=fake)
    assert fake.calls[-1][1] == "/me/player/volume?volume_percent=100&device_id=e1"
    spotify.control("transfer", device_id="g1", http=fake)
    assert fake.calls[-1][:3] == ("PUT", "/me/player", {"device_ids": ["g1"], "play": True})
    with pytest.raises(spotify.SpotifyError):
        spotify.control("transfer", http=fake)


def test_friendly_errors():
    fake = FakeSpotify({("PUT", "/me/player/play"): Resp(404, {"error": {"status": 404, "message": "Device not found",
                                                                         "reason": "NO_ACTIVE_DEVICE"}}),
                        ("PUT", "/me/player/pause"): Resp(403, {"error": {"status": 403, "message": "x", "reason": "PREMIUM_REQUIRED"}})})
    connect(fake)
    with pytest.raises(spotify.SpotifyError, match="pick one"):
        spotify.control("resume", http=fake)
    with pytest.raises(spotify.SpotifyError, match="Premium"):
        spotify.control("pause", http=fake)
    store.put("spotify_auth", {})
    with pytest.raises(spotify.SpotifyError, match="admin page"):
        spotify.devices(http=fake)


def test_voice_uses_spotify_connect_and_falls_back(monkeypatch):
    from ghost_server.tools import devices
    from ghost_server.tools import Ctx
    store.put("spotify_client_id", "abc123")
    store.put("spotify_auth", {"refresh_token": "rt", "access_token": "at", "expires": time.time() + 999})
    speakers = [{"id": "e1", "name": "Kitchen Echo"}, {"id": "g1", "name": "Everywhere"}]
    sent = []
    monkeypatch.setattr(spotify, "devices", lambda http=None: [dict(d, type="Speaker", active=False, volume=None,
                                                                    can_volume=True, restricted=False) for d in speakers])
    monkeypatch.setattr(spotify, "search", lambda q, http=None: {
        "tracks": [{"uri": "spotify:track:1", "kind": "track", "title": "My Happiness", "subtitle": "Powderfinger"}],
        "artists": [{"uri": "spotify:artist:p", "kind": "artist", "title": "Powderfinger", "subtitle": ""}],
        "albums": [], "playlists": []})
    monkeypatch.setattr(spotify, "control", lambda *a, **k: sent.append((a, k)) or "ok")
    ctx = Ctx(device_id="d", device_name="Hub")
    said = devices.speaker_music({"query": "powderfinger", "where": "the kitchen echo"}, ctx)
    assert said == "Playing Powderfinger on Kitchen Echo." and sent[-1][0] == ("play", "spotify:artist:p", "e1")
    said = devices.speaker_music({"query": "my happiness", "where": "every room"}, ctx)
    assert said == "Playing My Happiness by Powderfinger on Everywhere." and sent[-1][0][2] == "g1"
    assert devices.speaker_music({"action": "next"}, ctx) == "Skipped." and sent[-1] == (("next",), {"device_id": ""})
    # a room Spotify doesn't know goes the Alexa way (no Echo link here, so it says so)
    assert "No Echo speakers are linked" in devices.speaker_music({"query": "jazz", "where": "garage"}, ctx)
    def nothing_active(*a, **k):
        raise spotify.SpotifyError("No speaker is playing Spotify right now — pick one to play on.")
    monkeypatch.setattr(spotify, "control", nothing_active)
    assert "No Echo speakers are linked" in devices.speaker_music({"query": "jazz"}, ctx)


def test_backup_sign_in_by_pasting_the_address():
    fake = FakeSpotify()
    store.put("spotify_client_id", "abc123")
    url = spotify.login_url(spotify.PASTE_REDIRECT)
    state = parse_qs(urlparse(url).query)["state"][0]
    with pytest.raises(spotify.SpotifyError, match="whole address"):
        spotify.finish_from_address("http://127.0.0.1:8888/callback", http=fake)
    spotify.finish_from_address(f"http://127.0.0.1:8888/callback?code=c0de&state={state}", http=fake)
    assert spotify.connected() and fake.tokens[0]["redirect_uri"] == spotify.PASTE_REDIRECT
    with pytest.raises(spotify.SpotifyError, match="cancelled"):
        spotify.finish_from_address("http://127.0.0.1:8888/callback?error=access_denied")


def test_like_add_to_playlist_and_more_like_this():
    now_playing = Resp(200, {"is_playing": True, "device": {"id": "e1", "name": "Kitchen Echo"},
                             "item": {"type": "track", "uri": "spotify:track:1", "name": "My Happiness",
                                      "artists": [{"name": "Powderfinger", "uri": "spotify:artist:p"}], "album": {}}})
    fake = FakeSpotify({("GET", "/me/player"): now_playing,
                        ("GET", "/me/playlists"): Resp(200, {"items": [{"type": "playlist", "uri": "spotify:playlist:c1",
                                                                        "name": "Chill Sunday", "owner": {"display_name": "Adam"}}]})})
    connect(fake)
    assert spotify.can_save() is False, "the fake sign-in didn't grant write scopes"
    assert spotify.like_current(http=fake) == "Saved My Happiness to your Liked Songs."
    assert fake.calls[-1][:2] == ("PUT", "/me/library?uris=spotify%3Atrack%3A1")
    assert spotify.add_current_to("chill", http=fake) == "Added My Happiness to Chill Sunday."
    assert fake.calls[-1][:3] == ("POST", "/playlists/c1/items", {"uris": ["spotify:track:1"]})
    with pytest.raises(spotify.SpotifyError, match="can't find"):
        spotify.add_current_to("gym", http=fake)
    assert spotify.more_like_current(http=fake) == "Playing more from Powderfinger."
    assert fake.calls[-1][:3] == ("PUT", "/me/player/play?device_id=e1", {"context_uri": "spotify:artist:p"})
    store.put("spotify_auth", {**store.get("spotify_auth"), "scope": "user-library-modify playlist-modify-private x"})
    assert spotify.can_save()


def test_a_song_keeps_going_after_it_ends():
    """A lone song stops dead when it ends: play it inside its album so the music carries on."""
    track = lambda uri, name, artist, album: {"type": "track", "uri": uri, "name": name,
                                             "artists": [{"name": artist}], "album": {"uri": album, "images": []}}
    fake = FakeSpotify({
        ("GET", "/search"): Resp(200, {
            "tracks": {"items": [track("spotify:track:1", "My Happiness", "Powderfinger", "spotify:album:5"),
                                 track("spotify:track:2", "Take Five", "Dave Brubeck", "spotify:album:6")]},
            "playlists": {"items": [{"type": "playlist", "uri": "spotify:playlist:9", "name": "Jazz Classics",
                                     "owner": {"display_name": "Spotify"}}]}}),
        ("GET", "/tracks/3"): Resp(200, {"album": {"uri": "spotify:album:8"}}),
    })
    connect(fake)
    assert spotify.best("my happiness", http=fake)["uri"] == "spotify:track:1"
    assert spotify.best("play my happiness by powderfinger", http=fake)["uri"] == "spotify:track:1"
    assert spotify.best("some jazz", http=fake)["uri"] == "spotify:playlist:9", "vague asks get a playlist"
    spotify.control("play", "spotify:track:1", "e1", http=fake)
    assert fake.calls[-1][:3] == ("PUT", "/me/player/play?device_id=e1",
                                  {"context_uri": "spotify:album:5", "offset": {"uri": "spotify:track:1"}})
    spotify.control("play", "spotify:track:3", http=fake)       # not seen in a search: looked up
    assert fake.calls[-1][2] == {"context_uri": "spotify:album:8", "offset": {"uri": "spotify:track:3"}}
    spotify.control("play", "spotify:track:4", http=fake)       # lookup fails: still plays the song
    assert fake.calls[-1][2] == {"uris": ["spotify:track:4"]}
