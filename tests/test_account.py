from types import SimpleNamespace


import pytest

from tests.test_whole_albums import backend, song, music_backend  # noqa: F401
from deezer_downloader import deezer
from deezer_downloader.deezer import Deezer403Exception, DeezerApiException


@pytest.fixture
def account(backend, monkeypatch):  # noqa: F811
    backend.library = ([("1", "Favorites"), ("2", "Mix"), ("3", "mix"), ("4", "Empty")], ["20"])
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
                    "albums": [{"ALB_ID": "20"}]}[json["tab"]]
            results = {"TAB": {json["tab"]: {"data": data}}}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"error": [], "results": results})


def test_get_account_library(monkeypatch):
    monkeypatch.setattr(deezer, "session", FakeSession(5))
    assert deezer.get_account_library() == ([("1", "Favorites"), ("2", "Mix")], ["20"])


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

    monkeypatch.setattr(deezer, "get_song_url", lambda token: "url")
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

    monkeypatch.setattr(deezer, "get_song_url", lambda token: "url")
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
    assert [t.kwargs for t in tasks] == [{"whole_albums": True}]
    tasks[0].state = "failed"
    assert client.post("/account/deezer", json={"whole_albums": False}).json["already_running"] is False
    assert client.post("/account/deezer", json={"whole_albums": 1}).status_code == 400
