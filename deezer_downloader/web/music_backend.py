import time
import os.path
from os.path import basename
import mpd
import platform
import shutil
from zipfile import ZipFile, ZIP_DEFLATED

from deezer_downloader.configuration import config
from deezer_downloader.youtubedl import youtubedl_download
from deezer_downloader.spotify import get_songs_from_spotify_website
from deezer_downloader.deezer import TYPE_TRACK, TYPE_ALBUM, TYPE_PLAYLIST, get_song_infos_from_deezer_website, download_song, parse_deezer_playlist, deezer_search, get_deezer_favorites, get_account_library
from deezer_downloader.deezer import Deezer403Exception, Deezer404Exception, DeezerApiException
from deezer_downloader.deezer import get_file_extension
from deezer_downloader import deezer

from deezer_downloader.threadpool_queue import ThreadpoolScheduler, report_progress
sched = ThreadpoolScheduler()

# downloading an account stops if there is less space left
MIN_FREE_SPACE = 2 * 1000 ** 3


def check_download_dirs_exist():
    for directory in [config["download_dirs"]["songs"], config["download_dirs"]["zips"], config["download_dirs"]["albums"],
                      config["download_dirs"]["playlists"], config["download_dirs"]["youtubedl"]]:
        os.makedirs(directory, exist_ok=True)


check_download_dirs_exist()


def make_song_paths_relative_to_mpd_root(songs, prefix=""):
    # ensure last slash
    config["mpd"]["music_dir_root"] = os.path.join(config["mpd"]["music_dir_root"], '')
    songs_paths_relative_to_mpd_root = []
    for song in songs:
        songs_paths_relative_to_mpd_root.append(prefix + song[len(config["mpd"]["music_dir_root"]):])
    return songs_paths_relative_to_mpd_root


def update_mpd_db(songs, add_to_playlist):
    # songs: list of music files or just a string (file path)
    if not config["mpd"].getboolean("use_mpd"):
        return
    print("Updating mpd database")
    timeout_counter = 0
    mpd_client = mpd.MPDClient(use_unicode=True)
    try:
        mpd_client.connect(config["mpd"]["host"], config["mpd"].getint("port"))
    except ConnectionRefusedError as e:
        print("ERROR connecting to MPD ({}:{}): {}".format(config["mpd"]["host"], config["mpd"]["port"], e))
        return
    mpd_client.update()
    if add_to_playlist:
        songs = [songs] if type(songs) is not list else songs
        songs = make_song_paths_relative_to_mpd_root(songs)
        while len(mpd_client.search("file", songs[0])) == 0:
            # c.update() does not block so wait for it
            if timeout_counter == 10:
                print("Tried it {} times. Give up now.".format(timeout_counter))
                return
            print("'{}' not found in the music db. Let's wait for it".format(songs[0]))
            timeout_counter += 1
            time.sleep(2)
        for song in songs:
            try:
                mpd_client.add(song)
                print("Added to mpd playlist: '{}'".format(song))
            except mpd.base.CommandError as mpd_error:
                print("ERROR adding '{}' to playlist: {}".format(song, mpd_error))


def clean_filename(path):
    path = path.replace("\t", " ")
    if any(platform.win32_ver()):
        path.replace("\"", "'")
        array_of_special_characters = ['<', '>', ':', '"', '/', '\\', '|', '?', '*']
    else:
        array_of_special_characters = ['/', ':', '"', '?']

    return ''.join([c for c in path if c not in array_of_special_characters])


def get_download_dir(name, song_format=None):
    # name: songs|albums|playlists
    # the configured format uses the configured directory, another format gets its own directory: <base>/mp3/albums
    extension = get_file_extension(song_format)
    if extension == get_file_extension():
        return config["download_dirs"][name]
    return os.path.join(config["download_dirs"]["base"], extension, name)


def download_song_and_get_absolute_filename(search_type, song, playlist_name=None, song_format=None):

    file_extension = get_file_extension(song_format)
    if search_type == TYPE_ALBUM:
        song_filename = "{:02d} - {} {}.{}".format(int(song['TRACK_NUMBER']),
                                                   song['ART_NAME'],
                                                   song['SNG_TITLE'],
                                                   file_extension)
    else:
        song_filename = "{} - {}.{}".format(song['ART_NAME'],
                                            song['SNG_TITLE'],
                                            file_extension)
    song_filename = clean_filename(song_filename)

    if search_type == TYPE_TRACK:
        absolute_filename = os.path.join(get_download_dir("songs", song_format), song_filename)
    elif search_type == TYPE_ALBUM:
        album_name = "{} - {}".format(song.get('ALB_ART_NAME', song.get('ART_NAME', None)), song['ALB_TITLE'])
        album_name = clean_filename(album_name)
        album_dir = os.path.join(get_download_dir("albums", song_format), album_name)
        os.makedirs(album_dir, exist_ok=True)
        absolute_filename = os.path.join(album_dir, song_filename)
    elif search_type == TYPE_PLAYLIST:
        assert type(playlist_name) is str
        playlist_name = clean_filename(playlist_name)
        playlist_dir = os.path.join(get_download_dir("playlists", song_format), playlist_name)
        os.makedirs(playlist_dir, exist_ok=True)
        absolute_filename = os.path.join(playlist_dir, song_filename)

    if os.path.exists(absolute_filename):
        print("Skipping song '{}'. Already exists.".format(absolute_filename))
    else:
        print("Downloading '{}'".format(song_filename))
        download_song(song, absolute_filename, song_format)
    return absolute_filename


def create_zip_file(songs_absolute_location):
    # take first song in list and take the parent dir (name of album/playlist")
    parent_dir = basename(os.path.dirname(songs_absolute_location[0]))
    location_zip_file = os.path.join(config["download_dirs"]["zips"], "{}.zip".format(parent_dir))
    print("Creating zip file '{}'".format(location_zip_file))
    with ZipFile(location_zip_file, 'w', compression=ZIP_DEFLATED) as zip:
        for song_location in songs_absolute_location:
            try:
                print("Adding song {}".format(song_location))
                zip.write(song_location, arcname=os.path.join(parent_dir, basename(song_location)))
            except FileNotFoundError:
                print("Could not find file '{}'".format(song_location))
    print("Done with the zip")
    return location_zip_file


def create_m3u8_file(songs_absolute_location):
    playlist_directory, __ = os.path.split(songs_absolute_location[0])
    # 00 as prefix => will be shown as first in dir listing
    m3u8_filename = "00 {}.m3u8".format(os.path.basename(playlist_directory))
    print("Creating m3u8 file: '{}'".format(m3u8_filename))
    m3u8_file_abs = os.path.join(playlist_directory, m3u8_filename)
    with open(m3u8_file_abs, "w", encoding="utf-8") as f:
        for song in songs_absolute_location:
            if os.path.exists(song):
                f.write(basename(song) + "\n")
    # add m3u8_file so that will be zipped to
    songs_absolute_location.append(m3u8_file_abs)
    return songs_absolute_location


@sched.register_command()
def download_deezer_song_and_queue(track_id, add_to_playlist):
    song = get_song_infos_from_deezer_website(TYPE_TRACK, track_id)
    try:
        absolute_filename = download_song_and_get_absolute_filename(TYPE_TRACK, song)
        update_mpd_db(absolute_filename, add_to_playlist)
        return make_song_paths_relative_to_mpd_root([absolute_filename])
    except DeezerApiException:
        # warning is printed in download_song_and_get_absolute_filename
        pass


@sched.register_command()
def download_deezer_album_and_queue_and_zip(album_id, add_to_playlist, create_zip):
    songs = get_song_infos_from_deezer_website(TYPE_ALBUM, album_id)
    songs_absolute_location = []
    for i, song in enumerate(songs):
        report_progress(i, len(songs))
        assert type(song) is dict
        try:
            absolute_filename = download_song_and_get_absolute_filename(TYPE_ALBUM, song)
            songs_absolute_location.append(absolute_filename)
        except Exception as e:
            print(f"Warning: {e}. Continuing with album...")
    update_mpd_db(songs_absolute_location, add_to_playlist)
    if create_zip:
        return [create_zip_file(songs_absolute_location)]
    return make_song_paths_relative_to_mpd_root(songs_absolute_location)


def check_free_space():
    free = shutil.disk_usage(config["download_dirs"]["base"]).free
    if free < MIN_FREE_SPACE:
        raise OSError("Stopped, only {:.1f} GB left in {}. Free some space and start again, existing files are skipped".format(
            free / 1000 ** 3, config["download_dirs"]["base"]))


def download_albums_of_songs(songs, album_ids=(), before_album=lambda: None):
    # songs: list of song dicts (e.g. the songs of a playlist)
    # album_ids: additional albums to download
    # before_album: called before each album, can raise an exception to stop
    # downloads the complete album of every song to the albums directory. Each album is only downloaded once
    # return (requested_files, all_files)
    #   requested_files: files of the songs passed to this function (same order)
    #   all_files: files of all downloaded albums
    files, all_files = download_albums(songs, album_ids, before_album)
    return get_files_of_songs(songs, files, None), all_files


def get_files_of_songs(songs, files, song_format):
    # files: {(song id, format): file}
    # a song that does not exist in this format is replaced by another format
    result = []
    for song in songs:
        song_id = str(song["SNG_ID"])
        file = files.get((song_id, song_format)) or next((f for (i, __), f in files.items() if i == song_id), None)
        if file:
            result.append(file)
    return result


def download_albums(songs, album_ids, before_album, song_formats=(None,)):
    # song_formats: every song is downloaded in each of these formats (None: the configured format)
    # return (files, all_files), files: {(song id, format): file}
    albums = {}
    for song in songs:
        album_id = str(song.get("ALB_ID") or "0")
        # songs without an album (e.g. uploaded by a user) are handled one by one
        key = album_id if album_id != "0" else "song-{}".format(song["SNG_ID"])
        albums.setdefault(key, (album_id, []))[1].append(song)
    for album_id in album_ids:
        albums.setdefault(album_id, (album_id, []))
    print("Downloading {} albums for {} songs".format(len(albums), len(songs)))

    files = {}

    def download(song, source):
        for song_format in song_formats:
            key = (str(song["SNG_ID"]), song_format)
            if key in files:
                continue
            try:
                files[key] = download_song_and_get_absolute_filename(TYPE_ALBUM, song, song_format=song_format)
            except Exception as e:
                print(f"Warning: {e}. Continuing with {source}...")

    for i, (album_id, requested_songs) in enumerate(albums.values()):
        report_progress(i, len(albums))
        before_album()
        album_songs = []
        if album_id != "0":
            try:
                album_songs = get_song_infos_from_deezer_website(TYPE_ALBUM, album_id)
            except Exception as e:
                print(f"Warning: Could not get album {album_id}: {e}. Only downloading the requested songs...")
        for song in album_songs:
            download(song, "album")
        # the album may be unavailable or list the song with a different id
        for song in requested_songs:
            if album_songs:
                song = {**song, "ALB_ART_NAME": album_songs[0].get("ALB_ART_NAME") or song["ART_NAME"]}
            download(song, "playlist")

    # two songs can have the same file name
    return files, list(dict.fromkeys(files.values()))


def create_album_playlist_file(playlist_name, songs_absolute_location, song_format=None):
    # m3u8 file in the playlist directory with relative links to the songs in the albums directory
    playlist_name = clean_filename(playlist_name)
    playlist_dir = os.path.join(get_download_dir("playlists", song_format), playlist_name)
    os.makedirs(playlist_dir, exist_ok=True)
    m3u8_file_abs = os.path.join(playlist_dir, "00 {}.m3u8".format(playlist_name))
    print("Creating m3u8 file: '{}'".format(m3u8_file_abs))
    with open(m3u8_file_abs, "w", encoding="utf-8") as f:
        for song in songs_absolute_location:
            f.write(os.path.relpath(song, playlist_dir) + "\n")
    return m3u8_file_abs


def create_albums_zip_file(playlist_name, requested_files, all_files):
    # zip layout: <playlist>/<album>/<song> and <playlist>/00 <playlist>.m3u8
    playlist_name = clean_filename(playlist_name)
    location_zip_file = os.path.join(config["download_dirs"]["zips"], "{}.zip".format(playlist_name))
    albums_dir = config["download_dirs"]["albums"]
    print("Creating zip file '{}'".format(location_zip_file))
    with ZipFile(location_zip_file, 'w', compression=ZIP_DEFLATED) as zip:
        for song in all_files:
            zip.write(song, arcname=os.path.join(playlist_name, os.path.relpath(song, albums_dir)))
        m3u8 = "".join(os.path.relpath(song, albums_dir) + "\n" for song in requested_files)
        zip.writestr("{0}/00 {0}.m3u8".format(playlist_name), m3u8)
    print("Done with the zip")
    return location_zip_file


def download_albums_of_playlist(playlist_name, songs, add_to_playlist, create_zip):
    requested_files, all_files = download_albums_of_songs(songs)
    if not all_files:
        raise DeezerApiException(f"Could not download any song of the playlist '{playlist_name}'")
    # only the songs of the playlist are queued, not the complete albums
    update_mpd_db(requested_files, add_to_playlist and len(requested_files) > 0)
    m3u8_file = create_album_playlist_file(playlist_name, requested_files)
    if create_zip:
        return [create_albums_zip_file(playlist_name, requested_files, all_files)]
    return make_song_paths_relative_to_mpd_root(all_files + [m3u8_file])


@sched.register_command()
def download_deezer_playlist_and_queue_and_zip(playlist_id, add_to_playlist, create_zip, whole_albums=True):
    playlist_name, songs = parse_deezer_playlist(playlist_id)
    if whole_albums:
        return download_albums_of_playlist(playlist_name, songs, add_to_playlist, create_zip)
    songs_absolute_location = []
    for i, song in enumerate(songs):
        report_progress(i, len(songs))
        try:
            absolute_filename = download_song_and_get_absolute_filename(TYPE_PLAYLIST, song, playlist_name)
            songs_absolute_location.append(absolute_filename)
        except Exception as e:
            print(f"Warning: {e}. Continuing with playlist...")
    update_mpd_db(songs_absolute_location, add_to_playlist)
    songs_with_m3u8_file = create_m3u8_file(songs_absolute_location)
    if create_zip:
        return [create_zip_file(songs_with_m3u8_file)]
    return make_song_paths_relative_to_mpd_root(songs_absolute_location)


def get_unique_playlist_name(name, playlist_id, used_names):
    # two playlists of an account can have the same name
    name = clean_filename(name).strip(" .")
    if not name or name.lower() in used_names:
        name = f"{name} ({playlist_id})".strip()
    used_names.add(name.lower())
    return name


# albums of the account, filled by load_deezer_account_albums
account_albums = []


@sched.register_command()
def load_deezer_account_albums():
    # collects the albums download_deezer_account would download, without downloading anything
    global account_albums
    playlists, saved_albums = get_account_library()
    song_formats = deezer.get_available_formats()
    albums = {}

    def add_album(item):
        return albums.setdefault(str(item["ALB_ID"]), {
            "id": str(item["ALB_ID"]),
            "title": item.get("ALB_TITLE") or "",
            "artist": item.get("ART_NAME") or "",
            "cover": item.get("ALB_PICTURE") or "",
            "saved": False,
            "songs": {},
            "playlists": [],
            "sizes": dict.fromkeys(song_formats, 0)
        })

    failed = []
    for i, (playlist_id, name) in enumerate(playlists):
        report_progress(i, len(playlists))
        try:
            __, songs = parse_deezer_playlist(playlist_id)
        except Exception as e:
            print(f"Warning: Could not get playlist '{name}': {e}")
            failed.append(name)
            continue
        for song in songs:
            if str(song.get("ALB_ID") or "0") == "0":
                continue
            album = add_album(song)
            if song["SNG_ID"] not in album["songs"]:
                album["songs"][song["SNG_ID"]] = song["SNG_TITLE"]
                for song_format in song_formats:
                    album["sizes"][song_format] += int(song.get(f"FILESIZE_{song_format}") or 0)
            if name not in album["playlists"]:
                album["playlists"].append(name)
    for saved_album in saved_albums:
        album = add_album(saved_album)
        album["saved"] = True
        # songs of a playlist only know the artist of the song
        album["artist"] = saved_album.get("ART_NAME") or album["artist"]
    account_albums = [{**album, "songs": list(album["songs"].values())} for album in albums.values()]
    if failed:
        raise DeezerApiException("These playlists could not be loaded: {}".format(", ".join(failed)))


@sched.register_command()
def download_deezer_account(whole_albums=True, excluded_albums=(), song_formats=(None,)):
    # downloads favorite songs, all playlists and all saved albums of the logged in account
    # excluded_albums: ids of albums to skip, including the songs of these albums
    # song_formats: list of FLAC|MP3_320|MP3_128, everything is downloaded in each format (None: the configured format)
    excluded_albums = set(excluded_albums)
    playlists_of_account, saved_albums = get_account_library()
    album_ids = [str(album["ALB_ID"]) for album in saved_albums if str(album["ALB_ID"]) not in excluded_albums]
    playlists = []
    used_names = set()
    failed = []
    for playlist_id, name in playlists_of_account:
        try:
            __, songs = parse_deezer_playlist(playlist_id)
        except Exception as e:
            print(f"Warning: Could not get playlist '{name}': {e}. Continuing with account...")
            failed.append(name)
            continue
        if not songs:
            continue
        name = get_unique_playlist_name(name, playlist_id, used_names)
        songs = [song for song in songs if str(song.get("ALB_ID")) not in excluded_albums]
        if songs:
            playlists.append((name, songs))
    print("Account has {} playlists (including favorites) and {} saved albums. {} albums are turned off".format(
        len(playlists_of_account), len(saved_albums), len(excluded_albums)))

    playlist_files = []
    if whole_albums:
        all_songs = [song for __, songs in playlists for song in songs]
        files_of_songs, all_files = download_albums(all_songs, album_ids, check_free_space, song_formats)
        for name, songs in playlists:
            for song_format in song_formats:
                files = get_files_of_songs(songs, files_of_songs, song_format)
                if files:
                    playlist_files.append(create_album_playlist_file(name, files, song_format))
    else:
        __, all_files = download_albums([], album_ids, check_free_space, song_formats)
        number_songs = sum(len(songs) for __, songs in playlists)
        done = 0
        for name, songs in playlists:
            files = {song_format: [] for song_format in song_formats}
            for song in songs:
                report_progress(done, number_songs)
                done += 1
                check_free_space()
                for song_format in song_formats:
                    try:
                        files[song_format].append(download_song_and_get_absolute_filename(TYPE_PLAYLIST, song, name, song_format))
                    except Exception as e:
                        print(f"Warning: {e}. Continuing with playlist...")
            for files_of_format in files.values():
                if files_of_format:
                    all_files += files_of_format
                    playlist_files.append(create_m3u8_file(list(files_of_format))[-1])

    if (playlists or album_ids) and not all_files:
        raise DeezerApiException("Could not download any song of the account")
    update_mpd_db(all_files, False)
    if failed:
        raise DeezerApiException("Everything else is done, but these playlists could not be loaded: {}".format(", ".join(failed)))
    # not all files: there can be thousands and /queue returns the result
    return make_song_paths_relative_to_mpd_root(playlist_files)


@sched.register_command()
def download_spotify_playlist_and_queue_and_zip(playlist_name, playlist_id, add_to_playlist, create_zip):
    songs = get_songs_from_spotify_website(playlist_id,
                                           config["proxy"]["server"])
    songs_absolute_location = []
    print(f"We got {len(songs)} songs from the Spotify playlist")
    for i, song_of_playlist in enumerate(songs):
        report_progress(i, len(songs))
        # song_of_playlist: string (artist - song)
        try:
            track_id = deezer_search(song_of_playlist, TYPE_TRACK)[0]['id'] #[0] can throw IndexError
            song = get_song_infos_from_deezer_website(TYPE_TRACK, track_id)
            absolute_filename = download_song_and_get_absolute_filename(TYPE_PLAYLIST, song, playlist_name)
            songs_absolute_location.append(absolute_filename)
        except Exception as e:
            print(f"Warning: Could not download Spotify song ({song_of_playlist}) on Deezer: {e}")
    update_mpd_db(songs_absolute_location, add_to_playlist)
    songs_with_m3u8_file = create_m3u8_file(songs_absolute_location)
    if create_zip:
        return [create_zip_file(songs_with_m3u8_file)]
    return make_song_paths_relative_to_mpd_root(songs_absolute_location)


@sched.register_command()
def download_youtubedl_and_queue(video_url, add_to_playlist):
    filename_absolute = youtubedl_download(video_url,
                                           config["download_dirs"]["youtubedl"],
                                           config["proxy"]["server"])
    update_mpd_db(filename_absolute, add_to_playlist)
    return make_song_paths_relative_to_mpd_root([filename_absolute])


@sched.register_command()
def download_deezer_favorites(user_id: str, add_to_playlist: bool, create_zip: bool):
    songs_absolute_location = []
    output_directory = f"favorites_{user_id}"
    favorite_songs = get_deezer_favorites(user_id)
    for i, fav_song in enumerate(favorite_songs):
        report_progress(i, len(favorite_songs))
        try:
            song = get_song_infos_from_deezer_website(TYPE_TRACK, fav_song)
            try:
                absolute_filename = download_song_and_get_absolute_filename(TYPE_PLAYLIST, song, output_directory)
                songs_absolute_location.append(absolute_filename)
            except Exception as e:
                print(f"Warning: {e}. Continuing with favorties...")
        except (IndexError, Deezer403Exception, Deezer404Exception) as msg:
            print(msg)
            print(f"Could not find song ({fav_song}) on Deezer?")
    update_mpd_db(songs_absolute_location, add_to_playlist)
    songs_with_m3u8_file = create_m3u8_file(songs_absolute_location)
    if create_zip:
        return [create_zip_file(songs_with_m3u8_file)]
    return make_song_paths_relative_to_mpd_root(songs_absolute_location)


if __name__ == '__main__':
    pass
    #download_spotify_playlist_and_queue_and_zip("test", '21wZXvtrERELL0bVtKtuUh', False, False)
