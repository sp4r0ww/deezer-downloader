// lets the user choose which albums "Download all" downloads
// only the disabled albums are saved, so new albums of the account are always on
const album_picker = (function() {
    const STORAGE_KEY = 'deezer_disabled_albums';
    const NO_COVER = 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==';
    const PAGE_SIZE = 105;
    const ALL = 'All', OTHER = 'Other', SYMBOL = '#';
    const LATIN = { 'Ø': 'O', 'Ł': 'L', 'Æ': 'A', 'Œ': 'O', 'Đ': 'D', 'Ð': 'D', 'Þ': 'T', 'ẞ': 'S' };

    let disabled = new Set();
    let cards = [];     // all albums: { album, text, artist_letter, title_letter, element, checkbox }
    let matches = [];   // albums that match search and filters
    let view = [];      // matches with the selected letter, sorted
    let visible = 0;    // number of albums of view that are on the page
    let letters = [];   // letters of matches
    let letter = null;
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

    // first letter for the catalogue: ".diedlonely" => D, "Énouement" => E, "Жуки" => Ж, "いとうかなこ" => Other
    function get_letter(name) {
        const first = (name.normalize('NFKC').match(/[\p{L}\p{N}]/u) || [''])[0].toUpperCase().charAt(0);
        if (/\p{Script=Cyrillic}/u.test(first)) return first;
        const base = LATIN[first] || first.normalize('NFD').charAt(0);
        if (/[A-Z]/.test(base)) return base;
        return /\p{L}/u.test(first) ? OTHER : SYMBOL;
    }

    function letter_of(card) {
        return $('#album-picker-sort').val() === 'title' ? card.title_letter : card.artist_letter;
    }

    function compare_letters(a, b) {
        const rank = l => l === SYMBOL ? 0 : l === OTHER ? 3 : /[A-Z]/.test(l) ? 1 : 2;
        return rank(a) - rank(b) || a.localeCompare(b);
    }

    function set_enabled(card, enabled) {
        if (enabled) {
            disabled.delete(card.album.id);
        } else {
            disabled.add(card.album.id);
        }
        show_enabled(card);
    }

    function show_enabled(card) {
        if (!card.element) return;
        const enabled = !disabled.has(card.album.id);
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
        update_count();
    }

    function update_count() {
        const off = view.filter(card => disabled.has(card.album.id)).length;
        $('#album-picker-count').text((letter === ALL ? '' : letter + ': ') + view.length + (view.length === 1 ? ' album' : ' albums') +
            (off ? ', ' + off + ' off' : ''));
        $('#album-picker-on').text('Turn on these ' + view.length).prop('disabled', !off);
        $('#album-picker-off').text('Turn off these ' + view.length).prop('disabled', off === view.length);
    }

    // search or filters changed
    function filter() {
        const words = $('#album-picker-search').val().toLowerCase().split(/\s+/).filter(Boolean);
        const source = $('#album-picker-source').val();
        const show = $('#album-picker-show').val();
        matches = cards.filter(card => {
            const album = card.album;
            const in_source = source === 'all' || (source === 'saved' ? album.saved : album.playlists.includes(source.slice(2)));
            const in_show = show === 'all' || (show === 'off') === disabled.has(album.id);
            return in_source && in_show && words.every(word => card.text.includes(word));
        });
        update_letters();
    }

    function update_letters() {
        const counts = new Map();
        matches.forEach(card => counts.set(letter_of(card), (counts.get(letter_of(card)) || 0) + 1));
        letters = [...counts.keys()].sort(compare_letters);
        if (letter !== ALL && !counts.has(letter)) {
            // start with A, not with the symbols
            letter = letters.find(l => l !== SYMBOL) || letters[0] || ALL;
        }
        $('#album-picker-letters').empty().append([ALL, ...letters].map(l => {
            const count = l === ALL ? matches.length : counts.get(l);
            return $('<button type="button" class="album-letter">').text(l)
                .attr({ title: count + (count === 1 ? ' album' : ' albums'), 'aria-pressed': String(l === letter) })
                .click(() => select_letter(l));
        }));
        show_view();
    }

    function select_letter(new_letter) {
        letter = new_letter;
        $('#album-picker-letters button').each((_, button) => $(button).attr('aria-pressed', String($(button).text() === letter)));
        show_view();
        // the bar is sticky: go back to the first album
        const picker = $('#album-picker')[0];
        if (picker.getBoundingClientRect().top < 0) picker.scrollIntoView();
    }

    function show_view() {
        const order = $('#album-picker-sort').val();
        const by_artist = (a, b) => a.album.artist.localeCompare(b.album.artist) || a.album.title.localeCompare(b.album.title);
        const by_title = (a, b) => a.album.title.localeCompare(b.album.title) || a.album.artist.localeCompare(b.album.artist);
        view = matches.filter(card => letter === ALL || letter_of(card) === letter).sort((a, b) => {
            const songs = a.album.songs.length - b.album.songs.length;
            if (order === 'few' && songs) return songs;
            if (order === 'many' && songs) return -songs;
            return compare_letters(letter_of(a), letter_of(b)) || (order === 'title' ? by_title : by_artist)(a, b);
        });
        visible = 0;
        $('#album-picker-grid')[0].replaceChildren();
        show_more();
        update_count();
    }

    // only the albums on the page exist as elements, a big account has thousands
    function show_more() {
        const page = view.slice(visible, visible + PAGE_SIZE);
        page.forEach(card => {
            if (!card.element) create_element(card);
            show_enabled(card);
        });
        $('#album-picker-grid')[0].append(...page.map(card => card.element));
        visible += page.length;

        const next_letter = letters[letters.indexOf(letter) + 1];
        const more = $('#album-picker-more').off('click');
        if (visible < view.length) {
            more.text('Show more (' + (view.length - visible) + ' left)').click(show_more).show();
        } else if (letter !== ALL && next_letter) {
            more.text('Next: ' + next_letter).click(() => select_letter(next_letter)).show();
        } else {
            more.hide();
        }
    }

    function create_cover(picture_id) {
        const image = $('<img loading="lazy" alt="">');
        if (!picture_id) return image.attr('src', NO_COVER);
        const url = deezer_downloader_api_root + '/cover/' + picture_id;
        let retries = 2;
        return image.on('error', () => {
            image.attr('src', NO_COVER);
            if (retries-- > 0) setTimeout(() => image.attr('src', url), 2000);
        }).attr('src', url);
    }

    function create_element(card) {
        const album = card.album;
        const songs = album.songs.length === 1 ? '1 song of yours' : album.songs.length + ' songs of yours';
        const details = [album.songs.length ? songs : '', album.saved ? 'saved album' : ''].filter(Boolean).join(', ');
        card.checkbox = $('<input type="checkbox">')[0];
        card.element = $('<label class="album-card">').append(
            card.checkbox,
            create_cover(album.cover),
            $('<div class="album-title">').text(album.title),
            $('<div>').text(album.artist),
            $('<div class="text-muted">').text(details)
        ).attr('title', [album.title + ' - ' + album.artist, ...album.songs.slice(0, 15),
                         ...(album.songs.length > 15 ? ['...'] : []),
                         ...(album.playlists.length ? ['', 'In: ' + album.playlists.join(', ')] : [])].join('\n'))[0];
        card.checkbox.addEventListener('change', () => {
            set_enabled(card, card.checkbox.checked);
            save();
            update_summary();
        });
    }

    function show_albums(data) {
        info = data;
        cards = data.albums.map(album => ({
            album,
            text: [album.title, album.artist, ...album.songs].join(' ').toLowerCase(),
            artist_letter: get_letter(album.artist),
            title_letter: get_letter(album.title)
        }));
        const playlists = [...new Set(data.albums.flatMap(album => album.playlists))];
        $('#album-picker-source').empty().append(
            $('<option value="all">').text('All playlists'),
            $('<option value="saved">').text('Saved albums'),
            playlists.map(name => $('<option>').val('p:' + name).text(name)));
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

    function load() {
        $.post(deezer_downloader_api_root + '/account/deezer/albums', '{}', () => poll(false)).fail(show_error);
    }

    // may_load: load the albums if the server does not have them yet
    function poll(may_load) {
        $.get(deezer_downloader_api_root + '/account/deezer/albums', function(data) {
            if (data.state === 'loading') {
                $('#album-picker-status').text(data.progress[1]
                    ? 'Loading playlist ' + (data.progress[0] + 1) + ' of ' + data.progress[1] + '...' : 'Loading...');
                setTimeout(() => poll(false), 700);
                return;
            }
            if (may_load && (data.state === 'none' || data.error)) {
                load();
                return;
            }
            $('#album-picker-load').prop('disabled', false).text('Reload albums');
            show_albums(data);
        }).fail(show_error);
    }

    function set_view(enabled) {
        view.forEach(card => set_enabled(card, enabled));
        save();
        update_summary();
    }

    $(document).ready(function() {
        $('#album-picker-load').click(function() {
            $(this).prop('disabled', true);
            $('#album-picker-status').text('Loading...');
            if (cards.length) {
                load();
            } else {
                poll(true);
            }
        });
        $('#album-picker-search').on('input', function() {
            // search in all letters
            letter = this.value.trim() ? ALL : null;
            filter();
        }).on('keydown', function(event) {
            // the body handles enter as "search for songs"
            if (event.key === 'Enter') event.stopPropagation();
        });
        $('#album-picker-source, #album-picker-show').change(filter);
        $('#album-picker-sort').change(update_letters);
        $('#album-picker-on').click(() => set_view(true));
        $('#album-picker-off').click(() => set_view(false));
        $('#deezer-account-whole-albums, #deezer-account-format').change(update_summary);
        update_summary();
    });

    return { disabled_albums: () => [...disabled], formats, get_letter };
})();
