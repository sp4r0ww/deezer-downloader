from pathlib import Path
from types import SimpleNamespace


import pytest

from tests.test_whole_albums import backend, song, music_backend  # noqa: F401
from deezer_downloader import deezer
from deezer_downloader.deezer import Deezer403Exception, DeezerApiException


SAVED_ALBUM = {"ALB_ID": "20", "ALB_TITLE": "Album 20", "ART_NAME": "Album Artist", "ALB_PICTURE": "c" * 32}


@pytest.fixture
def account(backend, monkeypatch):  # noqa: F811
    backend.library = ([("1", "Favorites"), ("2", "Mix"), ("3", "mix"), ("4", "Empty")], [SAVED_ALBUM])
    backend.playlists = {
        "1": [song(3, "10", 3), song(9, "404")],
        "2": [song(1, "10", 1)],
        "3": [song(2, "10", 2)],
        "4": [],
    }
    monkeypatch.setitem(music_backend.config["download_dirs"], "base", str(backend.path))
    monkeypatch.setattr(music_backend, "MIN_FREE_SPACE", 0)
    monkeypatch.setattr(music_backend, "get_account_library", lambda: backend.library)
    monkeypatch.setattr(music_backend, "parse_deezer_playlist", lambda i: ("ignored", backend.playlists[i]))
    return backend


def read_playlists(b):
    result = {}
    for m3u8 in (b.path / "playlists").glob("*/*.m3u8"):
        result[m3u8.parent.name] = [(m3u8.parent / line).resolve().read_text() for line in m3u8.read_text().splitlines()]
    return result


def test_account_with_whole_albums(account):
    music_backend.download_deezer_account()
    assert sorted(account.fetched_albums) == ["10", "20", "404"]
    assert sorted(account.downloaded) == ["1", "2", "3", "4", "5", "9"]
    assert read_playlists(account) == {"Favorites": ["3", "9"], "Mix": ["1"], "mix (3)": ["2"]}


def test_account_only_songs(account):
    music_backend.download_deezer_account(whole_albums=False)
    assert account.fetched_albums == ["20"]
    assert sorted(account.downloaded) == ["1", "2", "3", "4", "5", "9"]
    assert read_playlists(account) == {"Favorites": ["3", "9"], "Mix": ["1"], "mix (3)": ["2"]}


def test_account_can_be_continued(account):
    music_backend.download_deezer_account()
    account.downloaded.clear()
    music_backend.download_deezer_account()
    assert account.downloaded == []


@pytest.mark.parametrize("whole_albums", [True, False])
def test_account_stops_without_space(account, monkeypatch, whole_albums):
    monkeypatch.setattr(music_backend, "MIN_FREE_SPACE", 10 ** 30)
    with pytest.raises(OSError, match="left in"):
        music_backend.download_deezer_account(whole_albums=whole_albums)
    assert account.downloaded == []


def test_account_reports_broken_playlist(account):
    del account.playlists["2"]
    with pytest.raises(DeezerApiException, match="could not be loaded: Mix"):
        music_backend.download_deezer_account()
    assert sorted(account.downloaded) == ["1", "2", "3", "4", "5", "9"]


def test_empty_account(account):
    account.library = ([], [])
    assert music_backend.download_deezer_account() == []


@pytest.mark.parametrize("name, expected", [("..", "(7)"), ("", "(7)"), ("a/../b", "a..b"), ("Used", "Used (7)")])
def test_playlist_names(name, expected):
    assert music_backend.get_unique_playlist_name(name, "7", {"used"}) == expected


class FakeSession:
    def __init__(self, user_id):
        self.user_id = user_id

    def post(self, url, json=None):
        if "getUserData" in url:
            results = {"USER": {"USER_ID": self.user_id, "LOVEDTRACKS_ID": "1"}, "checkForm": "token"}
        else:
            assert "api_token=token" in url and json["user_id"] == self.user_id
            data = {"playlists": [{"PLAYLIST_ID": "1", "TITLE": "Loved"}, {"PLAYLIST_ID": 2, "TITLE": "Mix"}],
                    "albums": [SAVED_ALBUM]}[json["tab"]]
            results = {"TAB": {json["tab"]: {"data": data}}}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"error": [], "results": results})


def test_get_account_library(monkeypatch):
    monkeypatch.setattr(deezer, "session", FakeSession(5))
    assert deezer.get_account_library() == ([("1", "Favorites"), ("2", "Mix")], [SAVED_ALBUM])


def test_get_account_library_not_logged_in(monkeypatch):
    monkeypatch.setattr(deezer, "session", FakeSession(0))
    with pytest.raises(Deezer403Exception):
        deezer.get_account_library()


def test_interrupted_download_leaves_no_song(monkeypatch, tmp_path):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def raise_for_status(self):
            pass

        def iter_content(self, size):
            yield b"x"
            raise ConnectionError("gone")

    monkeypatch.setattr(deezer, "get_song_url", lambda token, song_format: "url")
    monkeypatch.setattr(deezer, "session", SimpleNamespace(get=lambda *args, **kwargs: Response()))
    out = tmp_path / "song.mp3"
    with pytest.raises(DeezerApiException):
        deezer.download_song({"TRACK_TOKEN": "t", "SNG_ID": "1"}, str(out))
    assert not out.exists()


@pytest.mark.parametrize("cover_works", [True, False])
def test_song_is_tagged_before_it_gets_its_name(monkeypatch, tmp_path, cover_works):
    from mutagen.mp3 import MP3
    out = tmp_path / "song.mp3"

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def raise_for_status(self):
            pass

    def decryptfile(response, key, fo):
        fo.write((b"\xff\xfb\x90\x00" + b"\0" * 413) * 20)

    def cover(picture_id):
        assert not out.exists()
        if not cover_works:
            raise deezer.requests.exceptions.ConnectionError("gone")
        return b"jpg"

    monkeypatch.setattr(deezer, "get_song_url", lambda token, song_format: "url")
    monkeypatch.setattr(deezer, "session", SimpleNamespace(get=lambda *args, **kwargs: Response()))
    monkeypatch.setattr(deezer, "decryptfile", decryptfile)
    monkeypatch.setattr(deezer, "downloadpicture", cover)
    monkeypatch.setattr(deezer, "sound_format", "MP3_320")
    song_dict = {"TRACK_TOKEN": "t", "SNG_ID": "1", "SNG_TITLE": "Title", "ART_NAME": "Artist", "ALB_PICTURE": "p"}
    deezer.download_song(song_dict, str(out))
    tags = MP3(out)
    assert tags["TIT2"].text == ["Title"]
    assert ("APIC:Cover" in tags) is cover_works
    assert [p.name for p in tmp_path.iterdir()] == ["song.mp3"]


def test_api_starts_account_only_once(monkeypatch):
    monkeypatch.setattr("deezer_downloader.deezer.init_deezer_session", lambda *args: None)
    from deezer_downloader.web import app as web
    tasks = []

    def enqueue(desc, command, **kwargs):
        tasks.append(SimpleNamespace(fn_name=command, state="waiting", kwargs=kwargs))
        return tasks[-1]

    monkeypatch.setattr(web.sched, "all_tasks", tasks)
    monkeypatch.setattr(web.sched, "enqueue_task", enqueue)
    client = web.app.test_client()
    assert client.post("/account/deezer", json={}).json["already_running"] is False
    assert client.post("/account/deezer", json={"whole_albums": False}).json["already_running"] is True
    assert [t.kwargs for t in tasks] == [{"whole_albums": True, "excluded_albums": [], "song_formats": [deezer.sound_format]}]
    tasks[0].state = "failed"
    assert client.post("/account/deezer", json={"whole_albums": False}).json["already_running"] is False
    assert client.post("/account/deezer", json={"whole_albums": 1}).status_code == 400


@pytest.mark.parametrize("whole_albums, fetched", [(True, ["404"]), (False, [])])
def test_account_without_excluded_albums(account, whole_albums, fetched):
    result = music_backend.download_deezer_account(whole_albums=whole_albums, excluded_albums=["10", "20"])
    assert account.fetched_albums == fetched
    assert account.downloaded == ["9"]
    assert read_playlists(account) == {"Favorites": ["9"]}
    assert result == ["playlists/Favorites/00 Favorites.m3u8"]


def test_everything_excluded(account):
    assert music_backend.download_deezer_account(excluded_albums=["10", "20", "404"]) == []


def test_load_albums(account, monkeypatch):
    monkeypatch.setattr(deezer, "web_sound_quality", {"lossless": True})
    account.playlists["1"] = [{**song(3, "10"), "FILESIZE_FLAC": "100"}, song(5, "20", artist="Guest"), song(-1, "0")]
    account.playlists["2"] = [{**song(3, "10"), "FILESIZE_FLAC": "100"}, {**song(1, "10"), "FILESIZE_FLAC": "50"}]
    music_backend.load_deezer_account_albums()
    first, second = music_backend.account_albums
    assert first == {"id": "10", "title": "Album 10", "artist": "Artist", "cover": "", "saved": False,
                     "songs": ["Song 3", "Song 1", "Song 2"], "playlists": ["Favorites", "Mix", "mix"], "sizes": {"FLAC": 150, "MP3_320": 0}}
    assert (second["id"], second["artist"], second["saved"], second["songs"]) == ("20", "Album Artist", True, ["Song 5"])
    assert account.downloaded == [] and account.fetched_albums == []


def test_load_albums_with_broken_playlist(account):
    del account.playlists["2"]
    with pytest.raises(DeezerApiException, match="Mix"):
        music_backend.load_deezer_account_albums()
    assert {album["id"] for album in music_backend.account_albums} == {"10", "404", "20"}


@pytest.fixture
def web(monkeypatch):
    monkeypatch.setattr("deezer_downloader.deezer.init_deezer_session", lambda *args: None)
    from deezer_downloader.web import app
    monkeypatch.setattr(app.sched, "all_tasks", [])
    return app


def test_api_albums(web, monkeypatch, tmp_path):
    client = web.app.test_client()
    assert client.get("/account/deezer/albums").json == {"state": "none"}
    task = SimpleNamespace(fn_name="load_deezer_account_albums", state="active", progress=1, progress_maximum=3, exception=None)
    web.sched.all_tasks.append(task)
    assert client.get("/account/deezer/albums").json == {"state": "loading", "progress": [1, 3]}
    client.post("/account/deezer/albums", json={})
    assert len(web.sched.all_tasks) == 1
    task.state, task.exception = "failed", Exception("<oh no>")
    monkeypatch.setattr(web, "BASE_DIR", tmp_path)
    monkeypatch.setattr(music_backend, "account_albums", [{"id": "10"}])
    result = client.get("/account/deezer/albums").json
    assert (result["state"], result["error"], result["albums"]) == ("done", "<oh no>", [{"id": "10"}])
    assert result["free_gb"] > 0


@pytest.mark.parametrize("value", ["10", [10], ["1; x"], {"10": 1}])
def test_api_invalid_excluded_albums(web, value):
    assert web.app.test_client().post("/account/deezer", json={"excluded_albums": value}).status_code == 400


def test_queue_shortens_arguments(web):
    task = SimpleNamespace(fn_name="x", description="x", kwargs={"excluded_albums": ["123456"] * 3000}, state="waiting",
                           result=None, exception=None, progress=0, progress_maximum=0)
    web.sched.all_tasks.append(task)
    assert len(web.app.test_client().get("/queue").data) < 3000


def test_cover(web, monkeypatch):
    client = web.app.test_client()
    asked = []
    monkeypatch.setattr(deezer, "get_cover_thumbnail", lambda picture_id: asked.append(picture_id) or b"jpg")
    response = client.get("/cover/" + "a" * 32)
    assert (response.data, response.mimetype) == (b"jpg", "image/jpeg")
    assert client.get("/cover/evil").status_code == 404
    assert client.get("/cover/..%2F" + "a" * 32).status_code == 404
    assert asked == ["a" * 32]

    def blocked(picture_id):
        raise deezer.requests.exceptions.HTTPError("403")
    monkeypatch.setattr(deezer, "get_cover_thumbnail", blocked)
    assert client.get("/cover/" + "a" * 32).status_code == 404


BOTH = ["FLAC", "MP3_320"]


@pytest.mark.parametrize("configured, other", [("FLAC", "mp3"), ("MP3_320", "flac")])
@pytest.mark.parametrize("whole_albums", [True, False])
def test_both_formats(account, monkeypatch, configured, other, whole_albums):
    monkeypatch.setattr(deezer, "sound_format", configured)
    result = music_backend.download_deezer_account(whole_albums=whole_albums, song_formats=BOTH)
    # the second format does not need more requests
    assert sorted(account.fetched_albums) == (["10", "20", "404"] if whole_albums else ["20"])
    assert sorted(account.downloaded) == sorted(["1", "2", "3", "4", "5", "9"] * 2)
    assert account.formats.count("FLAC") == account.formats.count("MP3_320") == 6
    extension = "flac" if configured == "FLAC" else "mp3"
    usual = [p for name in ("albums", "playlists") for p in (account.path / name).rglob("*.*") if p.is_file()]
    second = [p for p in (account.path / other).rglob("*.*") if p.is_file()]
    assert {p.suffix for p in usual} == {"." + extension, ".m3u8"}
    assert {p.suffix for p in second} == {"." + other, ".m3u8"}
    assert len(usual) == len(second) == 9
    assert len(result) == 6
    m3u8 = account.path / other / "playlists" / "Favorites" / "00 Favorites.m3u8"
    files = [m3u8.parent / line for line in m3u8.read_text().splitlines()]
    assert [f.read_text() for f in files] == ["3", "9"] and {f.suffix for f in files} == {"." + other}
    account.downloaded.clear()
    music_backend.download_deezer_account(whole_albums=whole_albums, song_formats=BOTH)
    assert account.downloaded == []


def test_song_that_exists_in_one_format(account, monkeypatch):
    monkeypatch.setattr(deezer, "sound_format", "FLAC")
    account.broken_songs = {("3", "FLAC")}
    music_backend.download_deezer_account(song_formats=BOTH)
    assert account.downloaded.count("3") == 1
    lines = (account.path / "playlists" / "Favorites" / "00 Favorites.m3u8").read_text().splitlines()
    assert [Path(line).suffix for line in lines] == [".mp3", ".flac"]
    assert read_playlists(account)["Favorites"] == ["3", "9"]


@pytest.mark.parametrize("lossless, formats, status", [
    (True, ["FLAC", "MP3_320"], 200), (True, ["MP3_320"], 200), (False, ["MP3_128"], 200), (False, ["FLAC"], 400),
    (True, [], 400), (True, "FLAC", 400), (True, ["FLAC", "FLAC"], 400), (True, [["FLAC"]], 400)])
def test_api_formats(web, monkeypatch, lossless, formats, status):
    monkeypatch.setattr(deezer, "web_sound_quality", {"lossless": lossless})
    calls = []
    monkeypatch.setattr(web.sched, "enqueue_task", lambda desc, command, **kwargs: calls.append(kwargs["song_formats"]))
    assert web.app.test_client().post("/account/deezer", json={"formats": formats}).status_code == status
    assert calls == ([formats] if status == 200 else [])


@pytest.mark.parametrize("lossless, options", [(True, 3), (False, 1)])
def test_format_selection(web, monkeypatch, lossless, options):
    monkeypatch.setattr(deezer, "web_sound_quality", {"lossless": lossless})
    monkeypatch.setattr(deezer, "sound_format", "MP3_320" if lossless else "MP3_128")
    html = web.app.test_client().get("/").data.decode()
    select = html.split('id="deezer-account-format"')[1].split("</select>")[0]
    assert select.count("<option") == options and select.count("selected") == 1
    assert ('value="FLAC,MP3_320">FLAC + MP3 320<' in select) is lossless


def test_format_is_requested_from_deezer(monkeypatch):
    asked = []

    def post(url, json, headers):
        asked.append(json["media"][0]["formats"][0]["format"])
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": [{"media": [{"sources": [{"url": "u"}]}]}]})
    monkeypatch.setattr(deezer.requests, "post", post)
    monkeypatch.setattr(deezer, "sound_format", "FLAC")
    deezer.get_song_url("t")
    deezer.get_song_url("t", "MP3_320")
    assert asked == ["FLAC", "MP3_320"]
