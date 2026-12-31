import os
from pathlib import Path
from zipfile import ZipFile

import pytest

from deezer_downloader import configuration

if configuration.config is None:
    default_config = Path(__file__).parents[1] / "deezer_downloader" / "cli" / "deezer-downloader.ini.template"
    configuration.load_config(os.environ.get("DEEZER_DOWNLOADER_CONFIG_FILE", default_config))

from deezer_downloader.web import music_backend
from deezer_downloader.deezer import DeezerApiException, Deezer404Exception


def song(sng_id, alb_id, track=1, artist="Artist", album=None):
    return {"SNG_ID": str(sng_id), "ALB_ID": alb_id, "TRACK_NUMBER": str(track), "ART_NAME": artist,
            "SNG_TITLE": f"Song {sng_id}", "ALB_TITLE": album or f"Album {alb_id}"}


ALBUMS = {
    "10": [song(1, "10", 1), song(2, "10", 2), song(3, "10", 3)],
    "20": [song(4, "20", 1), song(5, "20", 2, artist="Guest")],
}


@pytest.fixture
def backend(tmp_path, monkeypatch):
    dirs = music_backend.config["download_dirs"]
    old = {key: dirs[key] for key in ("songs", "albums", "zips", "playlists")}
    old_root = music_backend.config["mpd"]["music_dir_root"]
    for key in old:
        dirs[key] = str(tmp_path / key)
        (tmp_path / key).mkdir()
    music_backend.config["mpd"]["music_dir_root"] = str(tmp_path)

    class Backend:
        path = tmp_path
        playlist = []
        broken_songs = set()
        fetched_albums = []
        downloaded = []
        mpd = []

    b = Backend()
    b.fetched_albums, b.downloaded, b.mpd, b.formats = [], [], [], []

    def get_infos(search_type, album_id):
        b.fetched_albums.append(album_id)
        if album_id not in ALBUMS:
            raise Deezer404Exception("404")
        return [{**s, "ALB_ART_NAME": "Artist"} for s in ALBUMS[album_id]]

    def download_song(s, output_file, song_format=None):
        if s["SNG_ID"] in b.broken_songs or (s["SNG_ID"], song_format) in b.broken_songs:
            raise DeezerApiException("not available")
        b.downloaded.append(s["SNG_ID"])
        b.formats.append(song_format)
        Path(output_file).write_text(s["SNG_ID"])

    monkeypatch.setattr(music_backend, "parse_deezer_playlist", lambda _: ("My: Mix", b.playlist))
    monkeypatch.setattr(music_backend, "get_song_infos_from_deezer_website", get_infos)
    monkeypatch.setattr(music_backend, "download_song", download_song)
    monkeypatch.setattr(music_backend, "report_progress", lambda value, maximum: None)
    monkeypatch.setattr(music_backend, "update_mpd_db", lambda songs, add: b.mpd.append((list(songs), add)))
    yield b
    for key, value in old.items():
        dirs[key] = value
    music_backend.config["mpd"]["music_dir_root"] = old_root


def run(create_zip=False, add_to_playlist=False, **kwargs):
    return music_backend.download_deezer_playlist_and_queue_and_zip("1", add_to_playlist, create_zip, **kwargs)


def m3u8_songs(b):
    m3u8 = b.path / "playlists" / "My Mix" / "00 My Mix.m3u8"
    files = [(m3u8.parent / line).resolve() for line in m3u8.read_text().splitlines()]
    return [f.read_text() for f in files]


def test_downloads_every_album_once(backend):
    backend.playlist = [song(5, "20", 2, artist="Guest"), song(3, "10", 3), song(1, "10", 1)]
    result = run()
    assert backend.fetched_albums == ["20", "10"]
    assert sorted(backend.downloaded) == ["1", "2", "3", "4", "5"]
    assert sorted(p.name for p in (backend.path / "albums").iterdir()) == ["Artist - Album 10", "Artist - Album 20"]
    assert "albums/Artist - Album 10/02 - Artist Song 2.mp3" in result
    # the playlist file keeps the songs and the order of the playlist
    assert m3u8_songs(backend) == ["5", "3", "1"]


def test_only_playlist_songs_are_queued(backend):
    backend.playlist = [song(2, "10", 2)]
    run(add_to_playlist=True)
    files, add = backend.mpd[0]
    assert add is True
    assert [Path(f).read_text() for f in files] == ["2"]


def test_second_run_skips_existing_files(backend):
    backend.playlist = [song(1, "10")]
    run()
    run()
    assert backend.downloaded == ["1", "2", "3"]


def test_unavailable_album_falls_back_to_song(backend):
    backend.playlist = [song(9, "404"), song(1, "10")]
    run()
    assert sorted(backend.downloaded) == ["1", "2", "3", "9"]
    assert m3u8_songs(backend) == ["9", "1"]


def test_song_with_other_id_goes_to_the_album_directory(backend):
    backend.playlist = [song(77, "20", 2, artist="Guest")]
    run()
    assert sorted(backend.downloaded) == ["4", "5", "77"]
    assert len(list((backend.path / "albums").iterdir())) == 1
    assert m3u8_songs(backend) == ["77"]


@pytest.mark.parametrize("no_album", ["0", 0, None])
def test_songs_without_album(backend, no_album):
    backend.playlist = [song(-5, no_album, album="Upload"), song(-6, no_album, album="Upload")]
    run()
    assert backend.fetched_albums == []
    assert backend.downloaded == ["-5", "-6"]


def test_broken_songs_are_skipped(backend):
    backend.broken_songs = {"1"}
    backend.playlist = [song(1, "10"), song(2, "10", 2)]
    run()
    assert backend.downloaded == ["2", "3"]
    assert m3u8_songs(backend) == ["2"]


def test_nothing_downloaded_fails(backend):
    backend.broken_songs = {"9"}
    backend.playlist = [song(9, "404")]
    with pytest.raises(DeezerApiException):
        run()


def test_zip_contains_albums_and_playlist_file(backend):
    backend.playlist = [song(5, "20", 2, artist="Guest"), song(1, "10")]
    [zip_file] = run(create_zip=True)
    assert Path(zip_file).name == "My Mix.zip"
    with ZipFile(zip_file) as z:
        names = z.namelist()
        assert len(names) == 6
        lines = z.read("My Mix/00 My Mix.m3u8").decode().splitlines()
        assert [z.read("My Mix/" + line).decode() for line in lines] == ["5", "1"]


def test_whole_albums_disabled(backend):
    backend.playlist = [song(1, "10"), song(5, "20", 2)]
    run(whole_albums=False)
    assert backend.fetched_albums == []
    assert backend.downloaded == ["1", "5"]
    assert list((backend.path / "albums").iterdir()) == []
    assert m3u8_songs(backend) == ["1", "5"]


@pytest.mark.parametrize("extra, status, expected", [
    ({}, 200, True),
    ({"whole_albums": True}, 200, True),
    ({"whole_albums": False}, 200, False),
    ({"whole_albums": "yes"}, 400, None),
    ({"unknown": True}, 400, None),
])
def test_api_parameter(monkeypatch, extra, status, expected):
    monkeypatch.setattr("deezer_downloader.deezer.init_deezer_session", lambda *args: None)
    from deezer_downloader.web import app as web
    calls = []
    monkeypatch.setattr(web.sched, "enqueue_task", lambda desc, command, **kwargs: calls.append(kwargs))
    body = {"playlist_url": "1", "add_to_playlist": False, "create_zip": False, **extra}
    response = web.app.test_client().post("/playlist/deezer", json=body)
    assert response.status_code == status
    assert [c["whole_albums"] for c in calls] == ([] if expected is None else [expected])
