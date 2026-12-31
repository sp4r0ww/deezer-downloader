// lets the user choose which albums "Download all" downloads
// only the disabled albums are saved, so new albums of the account are always on
const album_picker = (function() {
    const STORAGE_KEY = 'deezer_disabled_albums';
    const NO_COVER = 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==';
    let disabled = new Set();
    let cards = []; // { album, element, checkbox, text }
    let info = {};

    try {
        disabled = new Set(JSON.parse(localStorage.getItem(STORAGE_KEY)) || []);
    } catch (e) {
        console.log("Could not read disabled albums", e);
    }

    function save() {
        try {
            localStorage.setItem(STORAGE_KEY, JSON.stringify([...disabled]));
        } catch (e) {
            console.log("Could not save disabled albums", e);
        }
    }

    function formats() {
        return $('#deezer-account-format').val().split(',');
    }

    function set_enabled(card, enabled) {
        if (enabled) {
            disabled.delete(card.album.id);
        } else {
            disabled.add(card.album.id);
        }
        card.checkbox.checked = enabled;
        card.element.classList.toggle('off', !enabled);
    }

    function update_summary() {
        const status = $('#album-picker-status');
        if (!cards.length) {
            $('#deezer_account_download').text('Download all');
            status.text(disabled.size ? disabled.size + ' albums are turned off. Click "Choose albums" to see them.' : '');
            return;
        }
        const whole_albums = $('#deezer-account-whole-albums').prop('checked');
        const enabled = cards.filter(card => !disabled.has(card.album.id));
        const size = enabled.reduce((sum, card) => {
            // saved albums are always downloaded completely
            const whole = whole_albums || card.album.saved;
            return sum + formats().reduce((gb, format) =>
                gb + (whole ? info.album_gb[format] : card.album.sizes[format] / 1e9), 0);
        }, 0);
        $('#deezer_account_download')
            .text(enabled.length === cards.length ? 'Download all' : 'Download ' + enabled.length + ' albums')
            .prop('disabled', !enabled.length);
        status.text(enabled.length + ' of ' + cards.length + ' albums are on, roughly ' + Math.ceil(size) + ' GB (' +
            $('#deezer-account-format option:selected').text().trim() + '). ' + Math.floor(info.free_gb) + ' GB free.')
            .toggleClass('text-danger', size > info.free_gb).toggleClass('text-muted', size <= info.free_gb);
    }

    function shown_cards() {
        return cards.filter(card => !card.element.hidden);
    }

    function update_count() {
        const count = shown_cards().length;
        $('#album-picker-count').text(count + ' shown');
        $('#album-picker-on, #album-picker-off').prop('disabled', !count);
    }

    function filter() {
        const words = $('#album-picker-search').val().toLowerCase().split(/\s+/).filter(Boolean);
        const source = $('#album-picker-source').val();
        const show = $('#album-picker-show').val();
        cards.forEach(card => {
            const album = card.album;
            const in_source = source === 'all' || (source === 'saved' ? album.saved : album.playlists.includes(source.slice(2)));
            const in_show = show === 'all' || (show === 'off') === disabled.has(album.id);
            card.element.hidden = !(in_source && in_show && words.every(word => card.text.includes(word)));
        });
        update_count();
    }

    function sort() {
        const order = $('#album-picker-sort').val();
        const by_name = (a, b) => a.album.artist.localeCompare(b.album.artist) || a.album.title.localeCompare(b.album.title);
        cards.sort((a, b) => {
            const songs = a.album.songs.length - b.album.songs.length;
            return (order === 'few' ? songs : order === 'many' ? -songs : 0) || by_name(a, b);
        });
        $('#album-picker-grid').append(cards.map(card => card.element));
    }

    function create_card(album) {
        const checkbox = $('<input type="checkbox">')[0];
        const songs = album.songs.length === 1 ? '1 song of yours' : album.songs.length + ' songs of yours';
        const details = [album.songs.length ? songs : '', album.saved ? 'saved album' : ''].filter(Boolean).join(', ');
        const image = $('<img loading="lazy" alt="">').attr('src', album.cover ? null : NO_COVER);
        if (album.cover) {
            image.one('error', () => image.attr('src', NO_COVER)).attr('src', deezer_downloader_api_root + '/cover/' + album.cover);
        }
        const element = $('<label class="album-card">').append(
            checkbox,
            image,
            $('<div class="album-title">').text(album.title),
            $('<div>').text(album.artist),
            $('<div class="text-muted">').text(details)
        ).attr('title', [album.title + ' - ' + album.artist, ...album.songs.slice(0, 15),
                         ...(album.songs.length > 15 ? ['...'] : []),
                         ...(album.playlists.length ? ['', 'In: ' + album.playlists.join(', ')] : [])].join('\n'))[0];
        const card = { album, element, checkbox, text: [album.title, album.artist, ...album.songs].join(' ').toLowerCase() };
        set_enabled(card, !disabled.has(album.id));
        checkbox.addEventListener('change', () => {
            set_enabled(card, checkbox.checked);
            save();
            update_summary();
        });
        return card;
    }

    function show_albums(data) {
        info = data;
        cards = data.albums.map(create_card);
        const playlists = [...new Set(data.albums.flatMap(album => album.playlists))];
        $('#album-picker-source').empty().append(
            $('<option value="all">').text('All playlists'),
            $('<option value="saved">').text('Saved albums'),
            playlists.map(name => $('<option>').val('p:' + name).text(name)));
        $('#album-picker-grid').empty();
        sort();
        filter();
        update_summary();
        $('#album-picker').prop('hidden', !cards.length);
        if (!cards.length) {
            $('#album-picker-status').text(data.error || 'No albums found in this account.');
        } else if (data.error) {
            // jGrowl expects html
            $.jGrowl($('<div>').text(data.error).html(), { life: 10000 });
        }
    }

    function show_error() {
        $('#album-picker-load').prop('disabled', false);
        $('#album-picker-status').text('Could not reach deezer-downloader. Is it still running?');
    }

    function poll() {
        $.get(deezer_downloader_api_root + '/account/deezer/albums', function(data) {
            if (data.state === 'loading') {
                $('#album-picker-status').text(data.progress[1]
                    ? 'Loading playlist ' + (data.progress[0] + 1) + ' of ' + data.progress[1] + '...' : 'Loading...');
                setTimeout(poll, 700);
                return;
            }
            $('#album-picker-load').prop('disabled', false).text('Reload albums');
            show_albums(data);
        }).fail(show_error);
    }

    function set_shown(enabled) {
        shown_cards().forEach(card => set_enabled(card, enabled));
        save();
        update_summary();
    }

    $(document).ready(function() {
        $('#album-picker-load').click(function() {
            $(this).prop('disabled', true);
            $('#album-picker-status').text('Loading...');
            $.post(deezer_downloader_api_root + '/account/deezer/albums', '{}', poll).fail(show_error);
        });
        $('#album-picker-search').on('input', filter).on('keydown', function(event) {
            // the body handles enter as "search for songs"
            if (event.key === 'Enter') event.stopPropagation();
        });
        $('#album-picker-source, #album-picker-show').change(filter);
        $('#album-picker-sort').change(sort);
        $('#album-picker-on').click(() => set_shown(true));
        $('#album-picker-off').click(() => set_shown(false));
        $('#deezer-account-whole-albums, #deezer-account-format').change(update_summary);
        update_summary();
    });

    return { disabled_albums: () => [...disabled], formats };
})();
