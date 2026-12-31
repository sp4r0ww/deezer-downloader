#!/usr/bin/env python3
import os
import re
import shutil
from pathlib import Path
from subprocess import Popen, PIPE
from functools import wraps
import atexit
from flask import Flask, render_template, request, jsonify, send_from_directory, abort, Response
from markupsafe import escape
import warnings
import giphypop
import requests

from deezer_downloader.configuration import config
from deezer_downloader import deezer
from deezer_downloader.web import music_backend
from deezer_downloader.web.music_backend import sched
from deezer_downloader.deezer import deezer_search, init_deezer_session

app = Flask(__name__)

warnings.filterwarnings("ignore", message="You are using the giphy public api key")
giphy = giphypop.Giphy()
# average size of a whole album in GB, only used for a rough estimate
ALBUM_SIZE_GB = {"FLAC": 0.133, "MP3_320": 0.048, "MP3_128": 0.019}
BASE_DIR = Path(config["download_dirs"]["base"]).resolve()


def init():
    sched.run_workers(config.getint('threadpool', 'workers'))
    init_deezer_session(config['proxy']['server'],
                        config['deezer']['quality'])

    @atexit.register
    def stop_workers():
        sched.stop_workers()


init()


def shorten(value, length=300):
    text = str(value)
    return text if len(text) <= length else text[:length] + "..."


def find_unfinished_task(command):
    for task in list(sched.all_tasks):
        if task.fn_name == command and task.state in ("waiting", "active"):
            return task


# user input validation
def validate_schema(*parameters_to_check, optional=()):
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kw):
            j = request.get_json(force=True)
            print("User request: {} with {}".format(request.path, shorten(j)))
            # check if all parameters are supplied by the user
            if set(j.keys()) - set(optional) != set(parameters_to_check):
                return jsonify({"error": 'parameters missing, required fields: {}'.format(parameters_to_check)}), 400
            if "type" in j.keys():
                if j['type'] not in ["album", "track", "artist", "album_track", "artist_album", "artist_top"]:
                    return jsonify({"error": "type must be album, track, artist, album_track, artist_album or artist_top"}), 400
            if "music_id" in j.keys():
                if type(j['music_id']) is not int:
                    return jsonify({"error": "music_id must be a integer"}), 400
            if "add_to_playlist" in j.keys():
                if type(j['add_to_playlist']) is not bool:
                    return jsonify({"error": "add_to_playlist must be a boolean"}), 400
            if "create_zip" in j.keys():
                if type(j['create_zip']) is not bool:
                    return jsonify({"error": "create_zip must be a boolean"}), 400
            if "whole_albums" in j.keys():
                if type(j['whole_albums']) is not bool:
                    return jsonify({"error": "whole_albums must be a boolean"}), 400
            if "excluded_albums" in j.keys():
                albums = j['excluded_albums']
                if type(albums) is not list or not all(type(a) is str and a.isdecimal() for a in albums):
                    return jsonify({"error": "excluded_albums must be a list of album ids (strings)"}), 400
            if "formats" in j.keys():
                available = deezer.get_available_formats()
                formats = j['formats']
                if type(formats) is not list or not formats or not all(f in available for f in formats) or len(set(formats)) != len(formats):
                    return jsonify({"error": "formats must be a list of these formats: {}".format(", ".join(available))}), 400
            if "query" in j.keys():
                if type(j['query']) is not str:
                    return jsonify({"error": "query is not a string"}), 400
                if j['query'] == "":
                    return jsonify({"error": "query is empty"}), 400
            if "url" in j.keys():
                if (type(j['url']) is not str) or (not j['url'].startswith("http")):
                    return jsonify({"error": "url is not a url. http... only"}), 400
            if "playlist_url" in j.keys():
                if type(j['playlist_url']) is not str:
                    return jsonify({"error": "playlist_url is not a string"}), 400
                if len(j['playlist_url'].strip()) == 0:
                    return jsonify({"error": "playlist_url is empty"}), 400
            if "playlist_name" in j.keys():
                if type(j['playlist_name']) is not str:
                    return jsonify({"error": "playlist_name is not a string"}), 400
                if len(j['playlist_name'].strip()) == 0:
                    return jsonify({"error": "playlist_name is empty"}), 400
            if "user_id" in j.keys():
                if type(j['user_id']) is not str or not j['user_id'].isnumeric():
                    return jsonify({"error": "user_id must be a numeric string"}), 400
            return f(*args, **kw)
        return wrapper
    return decorator


@app.route("/")
def index():
    return render_template("index.html",
                           api_root=config["http"]["api_root"],
                           static_root=config["http"]["static_root"],
                           song_formats=deezer.get_available_formats(),
                           default_format=deezer.sound_format,
                           use_mpd=str(config['mpd'].getboolean('use_mpd')).lower())


@app.route("/debug")
def show_debug():
    if "LOG_FILE" in os.environ:
        # check env LOG_FILE in Dockerfile
        # overwriting config value when using Docker
        cmd = f"tail -n 100 {os.environ['LOG_FILE']}"
    else:
        cmd = config["debug"]["command"]
    p = Popen(cmd, shell=True, stdout=PIPE)
    p.wait()
    stdout, __ = p.communicate()
    return jsonify({'debug_msg': stdout.decode()})


@app.route("/downloads/")
@app.route("/downloads/<path:path>")
def autoindex(path="."):
    requested = (BASE_DIR / path).resolve()

    if BASE_DIR not in requested.parents and requested != BASE_DIR:
        abort(403)
    if not requested.exists():
        abort(404)

    if requested.is_file():
        as_attachment = request.args.get("as_attachment", "true").lower() == "true"
        return send_from_directory(requested.parent, requested.name, as_attachment=as_attachment)

    rel_path = requested.relative_to(BASE_DIR)
    entries = []

    # check if BASE_DIR - requested path = same path
    if rel_path != Path("."):
        parent = "" if rel_path.parent == Path(".") else str(rel_path.parent)
        entries.append({"name": "..", "path": parent, "is_dir": True})

    for entry in sorted(requested.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        entry_rel = entry.name if rel_path == Path(".") else str(rel_path / entry.name)
        entries.append({
            "name": entry.name,
            "path": entry_rel,
            "is_dir": entry.is_dir(),
            "size": f"{round(entry.stat().st_size / (1000 ** 2), 2)} MB"
        })

    return render_template(
        "autoindex.html",
        entries=entries,
        current_path="" if rel_path == Path(".") else str(rel_path),
    )


@app.route('/queue', methods=['GET'])
def show_queue():
    """
    shows queued tasks
    return:
        json: [ { tasks } ]
    """
    results = [
        {'id': id(task),
         'description': escape(task.description),
         #'command': task.fn_name,
         'args': escape(shorten(task.kwargs)),
         'state': escape(task.state),
         'result': escape(task.result),
         'exception': escape(str(task.exception)),
         'progress': [task.progress, task.progress_maximum]
        } for task in sched.all_tasks
    ]
    return jsonify(results)


@app.route('/search', methods=['POST'])
@validate_schema("type", "query")
def search():
    """
    searches for available music in the Deezer library
    para:
        type: track|album|album_track
        query: search query
    return:
        json: [ { artist, id, (title|album) } ]
    """
    user_input = request.get_json(force=True)
    results = deezer_search(user_input['query'], user_input['type'])
    return jsonify(results)


@app.route('/download', methods=['POST'])
@validate_schema("type", "music_id", "add_to_playlist", "create_zip")
def deezer_download_song_or_album():
    """
    downloads a song or an album from Deezer to the dir specified in settings.py
    para:
        type: album|track
        music_id: id of the album or track (int)
        add_to_playlist: True|False (add to mpd playlist)
        create_zip: True|False (create a zip for the album)
    """
    user_input = request.get_json(force=True)
    desc = "Downloading {}".format(user_input['type'])
    if user_input['type'] == "track":
        task = sched.enqueue_task(desc, "download_deezer_song_and_queue",
                                  track_id=user_input['music_id'],
                                  add_to_playlist=user_input['add_to_playlist'])
    else:
        task = sched.enqueue_task(desc, "download_deezer_album_and_queue_and_zip",
                                  album_id=user_input['music_id'],
                                  add_to_playlist=user_input['add_to_playlist'],
                                  create_zip=user_input['create_zip'])
    return jsonify({"task_id": id(task), })


@app.route('/youtubedl', methods=['POST'])
@validate_schema("url", "add_to_playlist")
def youtubedl_download():
    """
    takes an url and tries to download it via youtuble-dl
    para:
        url: link to youtube (or something youtube-dl supports)
        add_to_playlist: True|False (add to mpd playlist)
    """
    user_input = request.get_json(force=True)
    desc = "Downloading via youtube-dl"
    task = sched.enqueue_task(desc, "download_youtubedl_and_queue",
                              video_url=user_input['url'],
                              add_to_playlist=user_input['add_to_playlist'])
    return jsonify({"task_id": id(task), })


@app.route('/playlist/deezer', methods=['POST'])
@validate_schema("playlist_url", "add_to_playlist", "create_zip", optional=("whole_albums",))
def deezer_playlist_download():
    """
    downloads a public Deezer playlist.
    By default the complete album of every song is downloaded to the albums directory.
    A directory with the name of the playlist will be created. It contains a m3u8 file
    with the songs of the playlist (and the songs itself if whole_albums is False).
    para:
        playlist_url: link to a public Deezer playlist (the id of the playlist works too)
        add_to_playlist: True|False (add to mpd playlist)
        create_zip: True|False (create a zip for the playlist)
        whole_albums: True|False (optional, default: True. False: only download the songs of the playlist)
    """
    user_input = request.get_json(force=True)
    whole_albums = user_input.get('whole_albums', True)
    desc = "Downloading albums of Deezer playlist" if whole_albums else "Downloading Deezer playlist"
    task = sched.enqueue_task(desc, "download_deezer_playlist_and_queue_and_zip",
                              playlist_id=user_input['playlist_url'],
                              add_to_playlist=user_input['add_to_playlist'],
                              create_zip=user_input['create_zip'],
                              whole_albums=whole_albums)
    return jsonify({"task_id": id(task), })


@app.route('/account/deezer', methods=['POST'])
@validate_schema(optional=("whole_albums", "excluded_albums", "formats"))
def deezer_account_download():
    """
    downloads everything saved in the account of the arl cookie: favorite songs, playlists and albums
    para:
        whole_albums: True|False (optional, default: True. False: only download the songs of the playlists/favorites)
        excluded_albums: list of album ids (optional). These albums and their songs are not downloaded
        formats: list of FLAC|MP3_320 or MP3_128 without premium (optional, default: the configured quality).
            Everything is downloaded in each format. A format that is not the configured one is saved in <base>/<flac|mp3>
    """
    user_input = request.get_json(force=True)
    # two of these tasks would write the same files
    task = find_unfinished_task("download_deezer_account")
    if task:
        return jsonify({"task_id": id(task), "already_running": True})
    task = sched.enqueue_task("Downloading Deezer account", "download_deezer_account",
                              whole_albums=user_input.get('whole_albums', True),
                              excluded_albums=user_input.get('excluded_albums', []),
                              song_formats=user_input.get('formats', [deezer.sound_format]))
    return jsonify({"task_id": id(task), "already_running": False})


@app.route('/account/deezer/albums', methods=['POST'])
@validate_schema()
def load_account_albums():
    """
    starts to load the albums /account/deezer would download. GET returns them
    """
    task = find_unfinished_task("load_deezer_account_albums")
    if not task:
        task = sched.enqueue_task("Loading albums of Deezer account", "load_deezer_account_albums")
    return jsonify({"task_id": id(task), })


@app.route('/account/deezer/albums', methods=['GET'])
def show_account_albums():
    """
    return:
        json: { state, progress, error, [ albums ], free_gb, album_gb: { format: size } }
        state: none|loading|done. If there is an error, the albums that could be loaded are returned
    """
    tasks = [task for task in list(sched.all_tasks) if task.fn_name == "load_deezer_account_albums"]
    if not tasks:
        return jsonify({"state": "none"})
    task = tasks[-1]
    if task.state in ("waiting", "active"):
        return jsonify({"state": "loading", "progress": [task.progress, task.progress_maximum]})
    return jsonify({
        "state": "done",
        "error": str(task.exception) if task.exception else None,
        "albums": music_backend.account_albums,
        "free_gb": shutil.disk_usage(BASE_DIR).free / 1000 ** 3,
        "album_gb": ALBUM_SIZE_GB
    })


@app.route('/cover/<picture_id>', methods=['GET'])
def show_cover(picture_id):
    # the image server of Deezer blocks some networks (e.g. VPNs), so the browser gets the covers from here
    if not re.fullmatch(r"[0-9a-f]{32}", picture_id):
        abort(404)
    try:
        cover = deezer.get_cover_thumbnail(picture_id)
    except requests.exceptions.RequestException:
        abort(404)
    return Response(cover, mimetype="image/jpeg", headers={"Cache-Control": "public, max-age=2592000"})


@app.route('/playlist/spotify', methods=['POST'])
@validate_schema("playlist_name", "playlist_url", "add_to_playlist", "create_zip")
def spotify_playlist_download():
    """
      1. /GET and parse the Spotify playlist (html)
      2. search every single song on Deezer. Use the first hit
      3. download the song from Deezer
    para:
        playlist_name: name of the playlist (used for the subfolder)
        playlist_url: link to Spotify playlist or just the id of it
        add_to_playlist: True|False (add to mpd playlist)
        create_zip: True|False (create a zip for the playlist)
    """
    user_input = request.get_json(force=True)
    desc = "Downloading Spotify playlist"
    task = sched.enqueue_task(desc, "download_spotify_playlist_and_queue_and_zip",
                              playlist_name=user_input['playlist_name'],
                              playlist_id=user_input['playlist_url'],
                              add_to_playlist=user_input['add_to_playlist'],
                              create_zip=user_input['create_zip'])
    return jsonify({"task_id": id(task), })


@app.route('/favorites/deezer', methods=['POST'])
@validate_schema("user_id", "add_to_playlist", "create_zip")
def deezer_favorites_download():
    """
    downloads favorite songs of a Deezer user (looks like this in the brwoser:
       https://www.deezer.com/us/profile/%%user_id%%/loved)
    a subdirecotry with the name of the user_id will be created.
    para:
        user_id: deezer user_id
        add_to_playlist: True|False (add to mpd playlist)
        create_zip: True|False (create a zip for the playlist)
    """
    user_input = request.get_json(force=True)
    desc = "Downloading Deezer favorites"
    task = sched.enqueue_task(desc, "download_deezer_favorites",
                              user_id=user_input['user_id'],
                              add_to_playlist=user_input['add_to_playlist'],
                              create_zip=user_input['create_zip'])
    return jsonify({"task_id": id(task), })
