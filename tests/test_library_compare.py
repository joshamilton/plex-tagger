################################################################################
### test_library_compare.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/library_compare.py: the values that the catalog calls for, the
### state of Plex (read from a small database and from answers of the API), the
### findings, the prediction of the scan, and the calls of the fill step.
################################################################################

import copy
import sqlite3

import pytest

import library_compare as lc
from library_compare import ALBUM_TYPE, ARTIST_TYPE, TRACK_TYPE
from plex_data import CatalogTrack

################################################################################
### A small catalog and a state of Plex that is right
################################################################################

def track(path, artist="Band", album_artist="", album="Hits", title="a", date="1980", genre="Rock", number="01", disc=""):
    return CatalogTrack(path, artist, album_artist, album, title, date, genre, number, disc)


F1980 = "Rock/Rock/Band/[1980] Hits"
F2000 = "Rock/Rock/Band/[2000] Hits"
FCOMP = "Rock/Pop/Va/[1999] Comp"

TRACKS = [
    track(f"{F1980}/01 - a.flac", date="1980", genre="Rock"),
    track(f"{F1980}/02 - b.flac", title="b", date="1985", genre="Blues", number="02"),
    track(f"{F2000}/Disc 1/01 - a.flac", date="2000", genre="Rock", disc="1"),
    track(f"{F2000}/Disc 2/01 - b.flac", title="b", date="2000", genre="Rock", disc="2"),
    track(f"{FCOMP}/01 - x.flac", artist="Guest", album_artist="Va", album="Comp", title="x", date="1999", genre="Pop"),
]


def expected_of(tracks=None):
    return lc.build_expected("lossless", sorted(tracks or TRACKS, key=lambda t: t.path))


def right_snapshot(expected=None) -> lc.Snapshot:
    """The state of Plex after a good rebuild: every value right and locked."""
    expected = expected or expected_of()
    snapshot = lc.Snapshot(10)
    row_ids = iter(range(100, 1000))
    artist_ids, album_ids = {}, {}
    for name, genres in expected.artists.items():
        artist_ids[name] = len(artist_ids) + 1
        snapshot.items[artist_ids[name]] = lc.PlexItem(
            artist_ids[name], ARTIST_TYPE, 0, name, name, genres=list(genres), locked={"title", "titleSort", "genre", *lc.EMPTY_FIELDS},
        )
    for number, (key, album) in enumerate(sorted(expected.albums.items()), start=10):
        album_ids[key] = number
        snapshot.items[number] = lc.PlexItem(
            number, ALBUM_TYPE, artist_ids[album.artist_row], album.title, album.title, year=int(album.date[:4]) if album.date else None,
            date=album.date, genres=list(album.genres),
            locked={"title", "titleSort", "originallyAvailableAt", "year", "genre", *lc.EMPTY_FIELDS},
        )
    for catalog in expected.tracks.values():
        row_id = next(row_ids)
        snapshot.items[row_id] = lc.PlexItem(
            row_id, TRACK_TYPE, album_ids[(catalog.artist_row, catalog.album_folder)], catalog.title, catalog.title,
            index=catalog.track_position, disc=catalog.disc_position, year=catalog.year, date=lc.year_date(catalog.year),
            track_artist=catalog.artist, path=catalog.path, genres=lc.track_genres(catalog),
            locked={"title", "titleSort", "index", "absoluteIndex", "originallyAvailableAt", "originalTitle", "genre", *lc.EMPTY_FIELDS},
        )
    return snapshot


def track_row(snapshot, path):
    return next(item for item in snapshot.items.values() if item.path == path)


def compare(snapshot, expected=None):
    expected = expected or expected_of()
    findings = lc.Findings()
    matched = lc.compare_library(snapshot, expected, findings)
    return findings, matched

################################################################################
### What Plex must hold
################################################################################

def test_the_album_date_is_the_earliest_date_of_its_tracks_on_january_first():
    expected = expected_of()
    assert expected.albums[("Band", F1980)].date == "1980-01-01"
    assert expected.albums[("Band", F2000)].date == "2000-01-01"


def test_the_album_genres_are_the_distinct_genres_in_order_of_first_use():
    expected = expected_of()
    assert expected.albums[("Band", F1980)].genres == ["Rock", "Blues"]
    assert expected.albums[("Band", F2000)].genres == ["Rock"]


def test_the_artist_genres_are_the_union_of_the_genres_of_its_albums_in_order_of_first_use():
    expected = expected_of()
    assert expected.artists == {"Band": ["Rock", "Blues"], "Va": ["Pop"]}


def test_the_artist_row_is_the_album_artist_else_the_artist():
    expected = expected_of()
    assert ("Va", FCOMP) in expected.albums and ("Guest", FCOMP) not in expected.albums
    assert expected.album_of(TRACKS[-1]).title == "Comp"


def test_a_year_is_written_as_the_date_that_plex_holds():
    assert lc.year_date(1970) == "1970-01-01" and lc.year_date(None) == ""
    assert lc.date_text(0) == "1970-01-01" and lc.date_text(None) == "" and lc.date_text(1735689600) == "2025-01-01"

################################################################################
### Tracks that the utility skips
################################################################################

@pytest.mark.parametrize("bad, reason", [
    (track(f"{F1980}/01 - a.flac", date="1980-05-01"), "DATE is not a four-digit year"),
    (track(f"{F1980}/01 - a.flac", date=""), "DATE is not a four-digit year"),
    (track(f"{F1980}/01 - a.flac", artist=""), "no ARTIST tag"),
    (track("Rock/Rock/Band/Hits/01 - a.flac"), "the path is not"),
    (track("Band/[1980] Hits/01 - a.flac"), "the path is not"),
    (track("Rock/Rock/Band/[1980] Hits/a.flac"), "the path is not"),
    (track("Rock/Rock/Band/[1980] Hits/Disc 1/Disc 2/01 - a.flac"), "the path is not"),
])
def test_a_track_that_lacks_what_the_utility_needs_is_skipped_with_its_reason(bad, reason):
    assert reason in lc.find_skip_reason(bad)
    expected = expected_of([bad, track(f"{F2000}/01 - a.flac", date="2000")])
    assert list(expected.skipped) == [bad.path] and bad.path not in expected.tracks
    assert [album.folder for album in expected.albums.values()] == [F2000]


@pytest.mark.parametrize("good", [
    track(f"{F1980}/01 - a.flac"),
    track(f"{F2000}/Disc 2/01 - b.flac", disc="2", date="2000"),
    track("Rock/Rock/Band/Studio/[1980] Hits/01 - a.flac"),
    track("Rock/Rock/Band/Box Set/[1980] Hits/Disc 01/001 - a.flac"),
])
def test_a_track_that_follows_the_standards_is_not_skipped(good):
    assert lc.find_skip_reason(good) == ""


def test_the_values_of_an_album_and_an_artist_come_from_the_tracks_that_are_not_skipped():
    skipped = track(f"{F1980}/03 - c.flac", date="19xx", genre="Jazz", number="03")
    expected = expected_of(TRACKS + [skipped])
    assert expected.albums[("Band", F1980)].genres == ["Rock", "Blues"]
    assert expected.artists["Band"] == ["Rock", "Blues"]
    assert len(expected.tracks) == 5 and expected.skipped == {skipped.path: "DATE is not a four-digit year"}


def test_a_skipped_track_is_neither_missing_nor_compared_and_gets_no_change():
    skipped = track(f"{F1980}/03 - c.flac", date="19xx", genre="Jazz", number="03")
    expected = expected_of(TRACKS + [skipped])
    snapshot = right_snapshot(expected_of())
    row = lc.PlexItem(900, TRACK_TYPE, 10, "wrong title", "other sort", path=skipped.path)
    snapshot.items[900] = row
    findings, matched = compare(snapshot, expected)
    assert findings.by_kind == {} and matched.skipped_ids == {900}
    assert all(plex_item.row_id != 900 for plex_item, _ in matched.tracks)
    assert lc.plan_fill(snapshot, expected, matched).call_count() == 0


def test_an_album_and_an_artist_that_hold_skipped_tracks_only_are_left_alone():
    skipped = track("Rock/Rock/Solo/[1990] Only/01 - a.flac", artist="Solo", album="Only", date="x", genre="Rock")
    expected = expected_of(TRACKS + [skipped])
    snapshot = right_snapshot(expected_of())
    snapshot.items[70] = lc.PlexItem(70, ARTIST_TYPE, 0, "Solo", "Solo, The")
    snapshot.items[71] = lc.PlexItem(71, ALBUM_TYPE, 70, "Only", "Only Album")
    snapshot.items[72] = lc.PlexItem(72, TRACK_TYPE, 71, "a", "a b", path=skipped.path)
    findings, matched = compare(snapshot, expected)
    assert findings.by_kind == {} and matched.skipped_ids == {70, 71, 72}
    assert lc.plan_fill(snapshot, expected, matched).call_count() == 0


def test_an_album_with_skipped_and_other_tracks_is_still_filled_from_the_other_tracks():
    skipped = track(f"{F1980}/03 - c.flac", date="19xx", number="03")
    expected = expected_of(TRACKS + [skipped])
    snapshot = scanned_snapshot(expected_of())
    snapshot.items[900] = lc.PlexItem(900, TRACK_TYPE, 10, "c", "c", path=skipped.path)
    plan = plan_for(snapshot, expected)
    assert (ALBUM_TYPE, "1980-01-01") in plan.dates and 900 not in sum(plan.locks.values(), [])

################################################################################
### Predict the scan
################################################################################

def test_folders_that_cannot_hold_each_others_positions_are_one_row_when_the_smaller_folder_is_first():
    # The folder with 1 position is taken first. The folder with 2 positions then finds position 1 taken and
    # position 2 free: track 1 starts a new row, and track 2 joins the first row.
    tracks = [track(f"{F1980}/01 - a.flac"), track(f"{F2000}/01 - a.flac", date="2000"), track(f"{F2000}/02 - b.flac", date="2000", number="02")]
    assert lc.predict_rows(expected_of(tracks)) == [("Band", "Hits", [F1980, F2000])]


def test_folders_with_the_same_positions_are_separate_rows():
    tracks = [track(f"{F1980}/01 - a.flac"), track(f"{F2000}/01 - a.flac", date="2000")]
    assert lc.predict_rows(expected_of(tracks)) == []


def test_a_folder_with_disc_numbers_never_collides_with_one_without():
    tracks = [
        track(f"{F1980}/01 - a.flac"), track(f"{F2000}/Disc 1/01 - a.flac", date="2000", disc="1"),
    ]
    assert lc.predict_rows(expected_of(tracks)) == [("Band", "Hits", [F1980, F2000])]


def test_folders_of_albums_with_different_titles_are_never_one_row():
    tracks = [track(f"{F1980}/01 - a.flac"), track(f"{F2000}/01 - a.flac", album="Other", date="2000")]
    assert lc.predict_rows(expected_of(tracks)) == []

################################################################################
### The state of Plex
################################################################################

def make_library_database(path):
    connection = sqlite3.connect(path)
    connection.executescript(
        'CREATE TABLE metadata_items (id INTEGER PRIMARY KEY, library_section_id integer, parent_id integer, '
        'metadata_type integer, guid text, title text, title_sort text, "index" integer, absolute_index integer, year integer, '
        'originally_available_at integer, original_title text, summary text, studio text, tagline text, '
        'content_rating text, audience_rating float, rating float, tags_collection text, tags_country text, '
        'user_thumb_url text, user_art_url text, user_banner_url text, user_music_url text, user_clear_logo_url text, '
        'user_square_art_url text);'
        'CREATE TABLE tags (id INTEGER PRIMARY KEY, tag text, tag_type integer);'
        'CREATE TABLE taggings (id INTEGER PRIMARY KEY, metadata_item_id integer, tag_id integer, "index" integer);'
        'CREATE TABLE media_items (id INTEGER PRIMARY KEY, metadata_item_id integer);'
        'CREATE TABLE media_parts (id INTEGER PRIMARY KEY, media_item_id integer, file text);'
        'CREATE TABLE media_streams (id INTEGER PRIMARY KEY, media_item_id integer, media_part_id integer);'
        'CREATE TABLE metadata_item_settings (id INTEGER PRIMARY KEY, guid text);'
        'CREATE TABLE metadata_item_views (id INTEGER PRIMARY KEY, library_section_id integer, guid text);'
        'CREATE TABLE play_queues (id INTEGER PRIMARY KEY);'
        'CREATE TABLE play_queue_items (id INTEGER PRIMARY KEY, play_queue_id integer, metadata_item_id integer);'
        "INSERT INTO tags VALUES (1, 'Rock', 1), (2, 'Blues', 1), (3, 'Calm', 300), (4, 'Warm', 300), (5, 'Indie', 301);"
        "INSERT INTO metadata_items (id, library_section_id, metadata_type, title, title_sort, summary, user_banner_url) "
        "VALUES (1, 10, 8, 'Band', 'Band', 'A biography', 'upload://banners/x');"
        "INSERT INTO metadata_items (id, library_section_id, parent_id, metadata_type, title, title_sort, year, "
        "originally_available_at, studio, rating, audience_rating, tags_country, user_thumb_url, user_art_url) "
        "VALUES (2, 10, 1, 9, 'Hits', 'Hits', 1970, 0, 'A label', 8.5, 0, 'Spain|Italy', 'upload://posters/x', '');"
        'INSERT INTO metadata_items (id, library_section_id, parent_id, metadata_type, title, title_sort, "index", '
        "absolute_index, year, originally_available_at, original_title, tagline, content_rating) "
        "VALUES (3, 10, 2, 10, 'The Song', 'Song', 1, 2, 1999, 915148800, 'Band', 'A tagline', 'PG');"
        "INSERT INTO metadata_items (id, library_section_id, metadata_type, title, title_sort) VALUES (4, 3, 8, 'Other section', 'x');"
        "INSERT INTO taggings (metadata_item_id, tag_id, \"index\") VALUES (2, 2, 1), (2, 1, 0), (2, 3, 0), (3, 4, 1), "
        "(3, 3, 0), (3, 1, 0), (3, 5, 0), (4, 1, 0);"
        "INSERT INTO media_items VALUES (1, 3);"
        "INSERT INTO media_parts VALUES (1, 1, '/volume1/TheLibrary/Audio/Lossless/Rock/Rock/Band/[1970] Hits/01 - The Song.flac');"
        # The rows that the delete step counts: the play state of the track 3 (a music item) and of an item that
        # is not there, plays of section 10 and of another section, queue items, a tagging without an item, and
        # a media stream whose part is not there.
        "UPDATE metadata_items SET guid = 'com.plexapp.agents.none://' || id || '?lang=xn';"
        "INSERT INTO metadata_item_settings (guid) VALUES ('com.plexapp.agents.none://3?lang=xn'), "
        "('com.plexapp.agents.none://999?lang=xn');"
        "INSERT INTO metadata_item_views (library_section_id, guid) VALUES (10, 'x'), (10, 'y'), (3, 'z');"
        "INSERT INTO play_queues VALUES (1), (2);"
        "INSERT INTO play_queue_items (play_queue_id, metadata_item_id) VALUES (1, 3), (2, 999);"
        "INSERT INTO taggings (metadata_item_id, tag_id, \"index\") VALUES (999, 1, 0);"
        "INSERT INTO media_streams VALUES (1, 1, 1), (2, 1, 5);"
    )
    connection.commit()
    return connection


def test_the_state_is_read_from_a_database_copy(tmp_path):
    connection = make_library_database(tmp_path / "library.db")
    snapshot = lc.read_snapshot_from_database(connection, 10, "lossless")
    assert sorted(snapshot.items) == [1, 2, 3]
    artist, album, song = snapshot.items[1], snapshot.items[2], snapshot.items[3]
    assert artist.extras == {"summary": ["A biography"], "banner": ["upload://banners/x"]} and artist.locked is None
    assert (album.genres, album.date, album.year, album.parent_id) == (["Rock", "Blues"], "1970-01-01", 1970, 1)
    # The rating 8.5 is a value, the audience rating 0 and the empty background are not. A tag comes from the
    # taggings in their order, and a text copy that has no tagging is split at the bar.
    assert album.extras == {
        "studio": ["A label"], "rating": ["8.5"], "mood": ["Calm"], "thumb": ["upload://posters/x"],
        "country": ["Spain", "Italy"],
    }
    assert song.extras == {"tagline": ["A tagline"], "contentRating": ["PG"], "mood": ["Calm", "Warm"], "style": ["Indie"]}
    assert song.genres == ["Rock"]
    assert (song.title, song.title_sort, song.index, song.disc, song.date, song.track_artist, song.parent_id) == (
        "The Song", "Song", 1, 2, "1999-01-01", "Band", 2)
    assert song.path == "Rock/Rock/Band/[1970] Hits/01 - The Song.flac"
    assert lc.read_snapshot_from_database(connection, 3, "lossless").items[4].genres == ["Rock"]


def test_an_item_is_made_from_the_answer_of_the_api():
    item = lc.read_item_from_answer({
        "ratingKey": "3", "parentRatingKey": "2", "title": "The Song", "titleSort": "Song", "index": 1,
        "parentIndex": 2, "year": 1999, "originallyAvailableAt": "1999-01-01", "originalTitle": "Band",
        "summary": "", "studio": "A label", "rating": 0, "Genre": [{"tag": "Rock"}], "Mood": [{"tag": "Calm"}],
        "Similar": [{"tag": "Other"}], "thumb": "/library/metadata/3/thumb/1", "banner": "", "theme": "",
        "Image": [{"type": "clearLogo", "url": "/library/metadata/3/clearLogo/1"}, {"type": "coverPoster", "url": "/x"}, {"type": "backgroundSquare"}],
        "Media": [{"Part": [{"file": "/volume1/TheLibrary/Audio/Lossless/Rock/Rock/Band/[1999] Hits/01 - The Song.flac"}]}],
        "Field": [{"name": "title", "locked": True}, {"name": "index", "locked": False}],
    }, TRACK_TYPE, "lossless")
    assert (item.row_id, item.parent_id, item.title_sort, item.disc, item.date, item.track_artist) == (
        3, 2, "Song", 2, "1999-01-01", "Band")
    assert item.path == "Rock/Rock/Band/[1999] Hits/01 - The Song.flac"
    assert item.genres == ["Rock"] and item.locked == {"title"}
    assert item.extras == {
        "studio": ["A label"], "mood": ["Calm"], "similar": ["Other"], "thumb": ["/library/metadata/3/thumb/1"],
        "banner": ["set"], "clearLogo": ["/library/metadata/3/clearLogo/1"], "squareArt": ["set"],
    }


def test_an_answer_without_a_sort_title_has_the_title_as_its_sort_title():
    item = lc.read_item_from_answer({"ratingKey": "1", "title": "Band"}, ARTIST_TYPE, "lossless")
    assert item.title_sort == "Band" and item.locked is None and item.parent_id == 0

################################################################################
### Compare Plex with the catalog
################################################################################

def test_a_state_that_is_right_has_no_difference_and_needs_no_call():
    snapshot = right_snapshot()
    findings, matched = compare(snapshot)
    assert findings.by_kind == {}
    assert lc.plan_fill(snapshot, expected_of(), matched).call_count() == 0


@pytest.mark.parametrize("change, kind", [
    (lambda s: setattr(track_row(s, f"{F1980}/01 - a.flac"), "title", "wrong"), "track_title"),
    (lambda s: setattr(track_row(s, f"{F1980}/01 - a.flac"), "index", 9), "track_number"),
    (lambda s: setattr(track_row(s, f"{F2000}/Disc 1/01 - a.flac"), "disc", None), "disc_number"),
    (lambda s: setattr(track_row(s, f"{F1980}/01 - a.flac"), "disc", 1), "disc_number"),
    (lambda s: setattr(track_row(s, f"{F1980}/01 - a.flac"), "year", 2026), "track_date"),
    (lambda s: setattr(track_row(s, f"{F1980}/01 - a.flac"), "date", ""), "track_date"),
    (lambda s: setattr(track_row(s, f"{F1980}/01 - a.flac"), "track_artist", ""), "track_artist"),
    (lambda s: setattr(s.items[10], "title", "Wrong"), "album_title"),
    (lambda s: setattr(s.items[10], "year", 1970), "album_date"),
    (lambda s: setattr(s.items[10], "genres", ["Rock"]), "album_genres"),
    (lambda s: setattr(s.items[1], "genres", []), "artist_genres"),
    (lambda s: setattr(s.items[1], "title", "Not in the catalog"), "artist_row"),
    (lambda s: setattr(s.items[1], "title_sort", "Band, The"), "sort_title"),
    (lambda s: setattr(s.items[10], "extras", {"summary": ["text"]}), "empty_field"),
    (lambda s: setattr(track_row(s, f"{F1980}/01 - a.flac"), "genres", []), "track_genres"),
    (lambda s: setattr(track_row(s, f"{F1980}/01 - a.flac"), "genres", ["Rock", "Jazz"]), "track_genres"),
    (lambda s: s.items.pop(track_row(s, f"{F1980}/01 - a.flac").row_id), "missing_track"),
    (lambda s: setattr(track_row(s, f"{F1980}/01 - a.flac"), "path", "Rock/Rock/Band/[1980] Hits/99 - z.flac"), "missing_track"),
])
def test_each_difference_between_plex_and_the_catalog_is_a_finding(change, kind):
    snapshot = right_snapshot()
    change(snapshot)
    findings, _ = compare(snapshot)
    assert kind in findings.by_kind


def test_a_finding_keeps_the_count_and_every_example_with_the_old_and_the_new_value():
    snapshot = right_snapshot()
    for item in snapshot.of_type(TRACK_TYPE):
        item.title = "wrong " + item.title
    findings, _ = compare(snapshot)
    finding = findings.by_kind["track_title"]
    assert finding.count == 5 and len(finding.examples) == 5
    assert finding.examples[0] == (f"{FCOMP}/01 - x.flac", "wrong x", "x")


def test_a_track_of_another_folder_in_a_row_is_a_row_that_holds_two_folders():
    snapshot = right_snapshot()
    track_row(snapshot, f"{F2000}/Disc 1/01 - a.flac").parent_id = 10
    findings, matched = compare(snapshot)
    assert findings.by_kind["album_rows"].count >= 1
    assert matched.album_expected[10] is None
    assert matched.folders_of_row[10] == {F1980, F2000}


def test_two_rows_of_one_folder_and_a_row_without_tracks_are_findings():
    snapshot = right_snapshot()
    snapshot.items[50] = lc.PlexItem(50, ALBUM_TYPE, 1, "Empty", "Empty")
    snapshot.items[51] = copy.copy(snapshot.items[10])
    snapshot.items[51].row_id = 51
    track_row(snapshot, f"{F1980}/02 - b.flac").parent_id = 51
    findings, _ = compare(snapshot)
    old_values = [old for _, old, _ in findings.by_kind["album_rows"].examples]
    assert findings.by_kind["album_rows"].count == 2
    assert "row 50: no track" in old_values and "rows [10, 51]" in old_values


def test_a_track_without_a_partner_and_a_catalog_track_without_a_track_are_both_reported():
    snapshot = right_snapshot()
    snapshot.items[999] = lc.PlexItem(999, TRACK_TYPE, 10, "extra", "extra", path="Rock/Rock/Band/[1980] Hits/09 - extra.flac")
    del snapshot.items[track_row(snapshot, f"{FCOMP}/01 - x.flac").row_id]
    findings, _ = compare(snapshot)
    examples = findings.by_kind["missing_track"].examples
    assert ("Rock/Rock/Band/[1980] Hits/09 - extra.flac", "in Plex", "not in the catalog") in examples
    assert (f"{FCOMP}/01 - x.flac", "not in Plex", "in the catalog") in examples

################################################################################
### The fill step
################################################################################

class RecordingClient:
    """A stand-in for the Plex client that records the fill calls."""

    def __init__(self):
        self.calls = []

    def count_items(self, section, item_type):
        return 0

    def set_date(self, section, item_type, ids, date):
        self.calls.append(("date", item_type, tuple(ids), date))

    def set_genres(self, section, item_type, ids, genres):
        self.calls.append(("genres", item_type, tuple(ids), tuple(genres)))

    def remove_genre(self, section, item_type, ids, genre):
        self.calls.append(("remove_genre", item_type, tuple(ids), genre))

    def remove_tag(self, section, item_type, ids, field, name):
        self.calls.append(("remove_tag", item_type, tuple(ids), field, name))

    def clear_value(self, section, item_type, ids, field):
        self.calls.append(("clear", item_type, tuple(ids), field))

    def set_track_artist(self, section, ids, artist):
        self.calls.append(("artist", tuple(ids), artist))

    def set_disc(self, section, ids, disc):
        self.calls.append(("disc", tuple(ids), disc))

    def set_track_number(self, section, ids, number):
        self.calls.append(("track_number", tuple(ids), number))

    def set_track_title(self, section, ids, title):
        self.calls.append(("track_title", tuple(ids), title))

    def set_sort_title(self, section, item_type, row_id, text):
        self.calls.append(("sort", item_type, row_id, text))

    def edit_items(self, section, item_type, ids, fields):
        self.calls.append(("lock", item_type, tuple(ids), tuple(sorted(fields))))


def scanned_snapshot(expected=None):
    """The state after a scan: titles and numbers right, nothing else, nothing locked."""
    snapshot = right_snapshot(expected)
    for item in snapshot.items.values():
        item.locked = set()
        if item.item_type == TRACK_TYPE:
            item.year, item.date, item.track_artist, item.genres = None, "", "", []
        elif item.item_type == ALBUM_TYPE:
            item.year, item.date, item.genres = None, "", []
        else:
            item.genres = []
        item.title_sort = item.title
    return snapshot


def plan_for(snapshot, expected=None):
    expected = expected or expected_of()
    return lc.plan_fill(snapshot, expected, lc.match_tracks(snapshot, expected))


def test_after_a_scan_every_date_genre_and_track_artist_is_set_and_locked():
    plan = plan_for(scanned_snapshot())
    assert sorted((key, len(ids)) for key, ids in plan.dates.items()) == [
        ((ALBUM_TYPE, "1980-01-01"), 1), ((ALBUM_TYPE, "1999-01-01"), 1), ((ALBUM_TYPE, "2000-01-01"), 1),
        ((TRACK_TYPE, "1980-01-01"), 1), ((TRACK_TYPE, "1985-01-01"), 1), ((TRACK_TYPE, "1999-01-01"), 1),
        ((TRACK_TYPE, "2000-01-01"), 2),
    ]
    assert sorted(plan.genres) == [
        (ARTIST_TYPE, ("Pop",)), (ARTIST_TYPE, ("Rock", "Blues")), (ALBUM_TYPE, ("Pop",)),
        (ALBUM_TYPE, ("Rock",)), (ALBUM_TYPE, ("Rock", "Blues")), (TRACK_TYPE, ("Blues",)), (TRACK_TYPE, ("Pop",)),
        (TRACK_TYPE, ("Rock",)),
    ]
    assert {key: len(ids) for key, ids in plan.genres.items() if key[0] == TRACK_TYPE} == {
        (TRACK_TYPE, ("Rock",)): 3, (TRACK_TYPE, ("Blues",)): 1, (TRACK_TYPE, ("Pop",)): 1,
    }
    assert sum(len(ids) for ids in plan.track_artists.values()) == 5
    assert sorted(plan.track_artists) == ["Band", "Guest"]
    # Every title is its sort title, so there is no sort title call. Every row needs its locks.
    assert plan.sort_titles == []
    assert {item_type: len(ids) for item_type, ids in plan.locks.items()} == {ARTIST_TYPE: 2, ALBUM_TYPE: 3, TRACK_TYPE: 5}


def test_a_sort_title_that_differs_from_the_title_is_set_one_row_at_a_time():
    snapshot = scanned_snapshot()
    band = next(item for item in snapshot.of_type(ARTIST_TYPE) if item.title == "Band")
    band.title_sort = "Band, The"
    plan = plan_for(snapshot)
    assert plan.sort_titles == [(ARTIST_TYPE, band.row_id, "Band")]


def test_the_calls_are_sent_in_batches_of_100_and_grouped_by_value():
    tracks = [track(f"{F1980}/{number:03d} - a.flac", number=str(number)) for number in range(1, 251)]
    expected = expected_of(tracks)
    snapshot = scanned_snapshot(expected)
    plan = plan_for(snapshot, expected)
    client = RecordingClient()
    sent = lc.apply_fill(client, 10, plan)
    dates = [call for call in client.calls if call[0] == "date" and call[1] == TRACK_TYPE]
    assert [len(call[2]) for call in dates] == [100, 100, 50] and {call[3] for call in dates} == {"1980-01-01"}
    assert sent == len(client.calls) == plan.call_count()


def test_a_genre_that_must_go_is_removed_and_the_wanted_genres_are_set():
    snapshot = right_snapshot()
    snapshot.items[10].genres = ["Rock", "Indie"]
    plan = plan_for(snapshot)
    assert plan.genres_removed == [(ALBUM_TYPE, "Indie", [10])]
    assert plan.genres == {(ALBUM_TYPE, ("Rock", "Blues")): [10]}
    client = RecordingClient()
    lc.apply_fill(client, 10, plan)
    assert client.calls == [("remove_genre", ALBUM_TYPE, (10,), "Indie"), ("genres", ALBUM_TYPE, (10,), ("Rock", "Blues"))]


def test_a_value_that_is_right_and_not_locked_needs_only_a_lock():
    snapshot = right_snapshot()
    track_row(snapshot, f"{F1980}/01 - a.flac").locked.discard("originallyAvailableAt")
    plan = plan_for(snapshot)
    assert plan.dates == {(TRACK_TYPE, "1980-01-01"): [track_row(snapshot, f"{F1980}/01 - a.flac").row_id]}


def test_a_field_that_a_scan_read_and_is_not_locked_is_locked_without_a_value():
    snapshot = right_snapshot()
    snapshot.items[1].locked.discard("title")
    plan = plan_for(snapshot)
    assert dict(plan.locks) == {ARTIST_TYPE: [1]}
    client = RecordingClient()
    lc.apply_fill(client, 10, plan)
    names = sorted(f"{name}.locked" for name in ["title", "titleSort", *lc.EMPTY_FIELDS])
    assert client.calls == [("lock", ARTIST_TYPE, (1,), tuple(names))]


def test_a_field_that_must_be_empty_and_is_empty_is_locked_too():
    snapshot = right_snapshot()
    for name in ("summary", "mood", "thumb"):
        snapshot.items[1].locked.discard(name)
    plan = plan_for(snapshot)
    assert dict(plan.locks) == {ARTIST_TYPE: [1]} and not plan.clear_values and not plan.clear_tags
    assert set(lc.EMPTY_FIELDS) == {
        "summary", "studio", "tagline", "contentRating", "audienceRating", "rating", "mood", "style", "label", "format",
        "subformat", "collection", "country", "similar", "thumb", "art", "banner", "theme", "clearLogo", "squareArt",
    }


def test_a_second_fill_after_the_first_changes_nothing():
    """Apply the plan to a state, as the server would, and plan again: no call is left."""
    snapshot = scanned_snapshot()
    expected = expected_of()
    plan = plan_for(snapshot, expected)
    for (item_type, date), ids in plan.dates.items():
        for row_id in ids:
            item = snapshot.items[row_id]
            item.date, item.year = date, int(date[:4])
            item.locked.add("originallyAvailableAt")
            if item_type == ALBUM_TYPE:
                item.locked.add("year")
    for (item_type, genres), ids in plan.genres.items():
        for row_id in ids:
            snapshot.items[row_id].genres = list(genres)
            snapshot.items[row_id].locked.add("genre")
    for (item_type, name), ids in plan.clear_values.items():
        for row_id in ids:
            snapshot.items[row_id].extras.pop(name)
    for (item_type, name, tag), ids in plan.clear_tags.items():
        for row_id in ids:
            snapshot.items[row_id].extras[name].remove(tag)
            if not snapshot.items[row_id].extras[name]:
                snapshot.items[row_id].extras.pop(name)
    for artist, ids in plan.track_artists.items():
        for row_id in ids:
            snapshot.items[row_id].track_artist = artist
            snapshot.items[row_id].locked.add("originalTitle")
    for item_type, ids in plan.locks.items():
        for row_id in ids:
            snapshot.items[row_id].locked |= set(lc.READ_FIELDS[item_type]) | set(lc.EMPTY_FIELDS) | {"titleSort"}
    assert plan_for(snapshot, expected).call_count() == 0
    findings, _ = compare(snapshot, expected)
    assert findings.by_kind == {}


def apply_plan_to(snapshot, plan):
    """Set the values of the track groups of a plan and lock them, as the server would."""
    for disc, ids in plan.discs.items():
        for row_id in ids:
            snapshot.items[row_id].disc = disc
            snapshot.items[row_id].locked.add("absoluteIndex")
    for number, ids in plan.track_numbers.items():
        for row_id in ids:
            snapshot.items[row_id].index = number
            snapshot.items[row_id].locked.add("index")
    for title, ids in plan.track_titles.items():
        for row_id in ids:
            snapshot.items[row_id].title = snapshot.items[row_id].title_sort = title
            snapshot.items[row_id].locked.add("title")


def test_a_disc_that_the_scan_wrote_into_a_track_without_a_disc_is_cleared():
    snapshot = right_snapshot()
    row = track_row(snapshot, f"{F1980}/01 - a.flac")
    row.disc = 3
    plan = plan_for(snapshot)
    assert dict(plan.discs) == {None: [row.row_id]} and not plan.track_numbers and not plan.track_titles
    client = RecordingClient()
    lc.apply_fill(client, 10, plan)
    assert client.calls == [("disc", (row.row_id,), None)]


def test_a_track_with_another_disc_track_number_or_title_is_set_to_the_catalog_value():
    snapshot = right_snapshot()
    disc_row = track_row(snapshot, f"{F2000}/Disc 1/01 - a.flac")
    number_row = track_row(snapshot, f"{F1980}/01 - a.flac")
    title_row = track_row(snapshot, f"{F1980}/02 - b.flac")
    disc_row.disc, number_row.index, title_row.title = 5, 9, "wrong"
    plan = plan_for(snapshot)
    assert dict(plan.discs) == {1: [disc_row.row_id]}
    assert dict(plan.track_numbers) == {1: [number_row.row_id]}
    assert dict(plan.track_titles) == {"b": [title_row.row_id]}


def test_a_track_that_has_no_disc_in_plex_and_a_disc_in_the_catalog_gets_the_disc():
    snapshot = right_snapshot()
    row = track_row(snapshot, f"{F2000}/Disc 2/01 - b.flac")
    row.disc = None
    assert dict(plan_for(snapshot).discs) == {2: [row.row_id]}


def test_a_track_that_equals_the_catalog_is_not_planned_and_a_second_plan_is_empty():
    snapshot = right_snapshot()
    assert not plan_for(snapshot).discs and not plan_for(snapshot).track_numbers and not plan_for(snapshot).track_titles
    track_row(snapshot, f"{F1980}/01 - a.flac").disc = 3
    track_row(snapshot, f"{F1980}/01 - a.flac").index = 9
    track_row(snapshot, f"{F1980}/02 - b.flac").title = "wrong"
    plan = plan_for(snapshot)
    assert plan.call_count() == 3
    apply_plan_to(snapshot, plan)
    assert plan_for(snapshot).call_count() == 0
    findings, _ = compare(snapshot)
    assert findings.by_kind == {}


def test_a_catalog_disc_that_is_not_a_bare_number_is_planned_as_no_disc():
    tracks = [track(f"{F1980}/01 - a.flac", disc="1/2"), track(f"{F1980}/02 - b.flac", title="b", number="02", disc="  ")]
    expected = expected_of(tracks)
    snapshot = right_snapshot(expected)
    rows = snapshot.of_type(TRACK_TYPE)
    rows[0].disc, rows[1].disc = 1, 2
    plan = plan_for(snapshot, expected)
    assert dict(plan.discs) == {None: [rows[0].row_id, rows[1].row_id]}


def test_a_catalog_track_without_a_track_number_gets_no_track_number_call_and_the_check_reports_it():
    tracks = [track(f"{F1980}/01 - a.flac", number="x")]
    expected = expected_of(tracks)
    snapshot = right_snapshot(expected)
    snapshot.of_type(TRACK_TYPE)[0].index = 4
    assert not plan_for(snapshot, expected).track_numbers
    findings, _ = compare(snapshot, expected)
    assert "track_number" in findings.by_kind


def test_the_track_calls_are_grouped_by_value_and_sent_in_batches_of_100():
    tracks = [track(f"{F1980}/{number:03d} - a.flac", number=str(number), disc="2") for number in range(1, 251)]
    expected = expected_of(tracks)
    snapshot = right_snapshot(expected)
    for row in snapshot.of_type(TRACK_TYPE):
        row.disc, row.title = None, "wrong"
    plan = plan_for(snapshot, expected)
    client = RecordingClient()
    sent = lc.apply_fill(client, 10, plan)
    discs = [call for call in client.calls if call[0] == "disc"]
    titles = [call for call in client.calls if call[0] == "track_title"]
    assert [len(call[1]) for call in discs] == [100, 100, 50] and {call[2] for call in discs} == {2}
    assert [len(call[1]) for call in titles] == [100, 100, 50] and {call[2] for call in titles} == {"a"}
    assert sent == len(client.calls) == plan.call_count()


def test_the_titles_are_sent_before_the_sort_titles_and_the_discs_before_the_titles():
    snapshot = right_snapshot()
    row = track_row(snapshot, f"{F1980}/02 - b.flac")
    row.title, row.title_sort, row.disc = "wrong", "wrong", 3
    client = RecordingClient()
    lc.apply_fill(client, 10, plan_for(snapshot))
    names = [call[0] for call in client.calls]
    assert names.index("disc") < names.index("track_title") < names.index("sort")


def test_a_track_whose_title_changes_gets_the_catalog_title_as_its_sort_title():
    snapshot = right_snapshot()
    row = track_row(snapshot, f"{F1980}/02 - b.flac")
    row.title, row.title_sort = "old", "old"
    plan = plan_for(snapshot)
    assert plan.track_titles == {"b": [row.row_id]}
    assert plan.sort_titles == [(TRACK_TYPE, row.row_id, "b")]


def test_a_track_with_the_right_title_and_a_wrong_sort_title_gets_its_title_as_the_sort_title():
    snapshot = right_snapshot()
    row = track_row(snapshot, f"{F1980}/02 - b.flac")
    row.title_sort = "B, The"
    plan = plan_for(snapshot)
    assert not plan.track_titles and plan.sort_titles == [(TRACK_TYPE, row.row_id, "b")]


def test_the_counts_of_the_track_rows_are_by_track():
    plan = lc.FillPlan()
    plan.discs[None] += [3, 4]
    plan.discs[2] += [4]
    plan.track_numbers[7] += [3]
    plan.track_titles["x"] += [3, 5]
    plan.track_titles["y"] += [6]
    assert lc.fill_counts(plan) == {"track_disc": 2, "track_number": 1, "track_title": 3}
    assert plan.call_count() == 5


def test_a_row_that_is_skipped_gets_no_track_call():
    skipped = track(f"{F1980}/03 - c.flac", date="19xx", number="03")
    expected = expected_of(TRACKS + [skipped])
    snapshot = right_snapshot(expected_of())
    snapshot.items[900] = lc.PlexItem(900, TRACK_TYPE, 10, "other", "other", index=9, disc=4, path=skipped.path)
    assert plan_for(snapshot, expected).call_count() == 0


################################################################################
### The rename plan
################################################################################

def row_named(snapshot, item_type, title):
    return next(item for item in snapshot.of_type(item_type) if item.title == title)


def renames_for(snapshot, expected=None):
    expected = expected or expected_of()
    return lc.plan_renames(snapshot, lc.match_tracks(snapshot, expected))


def test_an_album_with_another_title_and_an_artist_row_with_another_name_are_planned():
    snapshot = right_snapshot()
    album, artist = row_named(snapshot, ALBUM_TYPE, "Comp"), row_named(snapshot, ARTIST_TYPE, "Va")
    album.title, artist.title = "Wrong", "Vaa"
    plan = renames_for(snapshot)
    assert plan.albums == {album.row_id: "Comp"} and plan.artists == {artist.row_id: "Va"} and plan.conflicts == []
    assert plan.call_count() == 2


def test_an_artist_row_whose_albums_want_two_names_is_a_conflict_and_gets_no_call():
    snapshot = right_snapshot()
    band = row_named(snapshot, ARTIST_TYPE, "Band")
    row_named(snapshot, ALBUM_TYPE, "Comp").parent_id = band.row_id  # the album of "Va" lies under the row of "Band"
    band.title = "Neither"
    plan = renames_for(snapshot)
    assert plan.conflicts == [band.row_id] and plan.artists == {} and plan.albums == {}


def test_a_row_that_equals_the_catalog_is_not_renamed_and_a_second_plan_is_empty():
    snapshot = right_snapshot()
    assert renames_for(snapshot).call_count() == 0
    album, artist = row_named(snapshot, ALBUM_TYPE, "Comp"), row_named(snapshot, ARTIST_TYPE, "Va")
    album.title, artist.title = "Wrong", "Wrong"
    plan = renames_for(snapshot)
    assert plan.albums == {album.row_id: "Comp"} and plan.artists == {artist.row_id: "Va"}
    for row_id, title in {**plan.albums, **plan.artists}.items():
        snapshot.items[row_id].title = title
    again = renames_for(snapshot)
    assert (again.artists, again.albums, again.conflicts) == ({}, {}, [])
    findings, _ = compare(snapshot)
    assert "album_title" not in findings.by_kind and "artist_row" not in findings.by_kind


def test_an_album_row_that_holds_two_folders_is_not_renamed():
    snapshot = right_snapshot()
    first = track_row(snapshot, f"{F1980}/01 - a.flac").parent_id
    track_row(snapshot, f"{F2000}/Disc 1/01 - a.flac").parent_id = first
    snapshot.items[first].title = "Wrong"
    plan = renames_for(snapshot)
    assert plan.albums == {} and plan.conflicts == []


def test_a_row_that_holds_skipped_tracks_only_is_not_renamed():
    skipped = track("Rock/Rock/Zed/[1980] Gone/01 - a.flac", artist="Zed", album="Gone", date="19xx")
    expected = expected_of(TRACKS + [skipped])
    snapshot = right_snapshot(expected_of())
    snapshot.items[40] = lc.PlexItem(40, ARTIST_TYPE, 0, "Wrong", "Wrong")
    snapshot.items[41] = lc.PlexItem(41, ALBUM_TYPE, 40, "Wrong", "Wrong")
    snapshot.items[900] = lc.PlexItem(900, TRACK_TYPE, 41, "a", "a", index=1, path=skipped.path)
    plan = renames_for(snapshot, expected)
    assert plan.albums == {} and plan.artists == {}


def snapshot_with_values():
    """A state that is right, except that values stand in fields that must be empty."""
    snapshot = right_snapshot()
    snapshot.items[1].extras = {"summary": ["A biography"], "banner": ["set"], "mood": ["Calm", "Warm"]}
    snapshot.items[10].extras = {"studio": ["A label"], "thumb": ["/x"], "squareArt": ["set"], "mood": ["Calm"]}
    for item in snapshot.of_type(TRACK_TYPE)[:3]:
        item.extras = {"contentRating": ["PG"], "similar": ["Other"]}
    return snapshot


def test_every_field_that_holds_a_value_is_made_empty_and_locked_with_one_call_for_each_value_and_name():
    snapshot = snapshot_with_values()
    plan = plan_for(snapshot)
    tracks = [item.row_id for item in snapshot.of_type(TRACK_TYPE)[:3]]
    assert dict(plan.clear_values) == {
        (ARTIST_TYPE, "summary"): [1], (ARTIST_TYPE, "banner"): [1], (ALBUM_TYPE, "studio"): [10],
        (ALBUM_TYPE, "thumb"): [10], (ALBUM_TYPE, "squareArt"): [10], (TRACK_TYPE, "contentRating"): tracks,
    }
    assert dict(plan.clear_tags) == {
        (ARTIST_TYPE, "mood", "Calm"): [1], (ARTIST_TYPE, "mood", "Warm"): [1], (ALBUM_TYPE, "mood", "Calm"): [10],
        (TRACK_TYPE, "similar", "Other"): tracks,
    }
    client = RecordingClient()
    sent = lc.apply_fill(client, 10, plan)
    assert sent == len(client.calls) == plan.call_count() == 10
    assert ("clear", TRACK_TYPE, tuple(tracks), "contentRating") in client.calls
    assert ("remove_tag", ARTIST_TYPE, (1,), "mood", "Warm") in client.calls


def test_the_clear_calls_are_sent_in_batches_of_100():
    snapshot = right_snapshot()
    for number in range(250):
        snapshot.items[1000 + number] = lc.PlexItem(
            1000 + number, TRACK_TYPE, 10, "t", "t", path=f"zzz/{number}", extras={"studio": ["x"]}
        )
    plan = plan_for(snapshot)
    assert [len(ids) for ids in plan.clear_values.values()] == [250]
    client = RecordingClient()
    lc.apply_fill(client, 10, plan)
    assert [len(call[2]) for call in client.calls if call[0] == "clear"] == [100, 100, 50]


def test_a_second_plan_after_the_clear_calls_sends_nothing():
    snapshot = snapshot_with_values()
    plan = plan_for(snapshot)
    for (item_type, name), ids in plan.clear_values.items():
        for row_id in ids:
            snapshot.items[row_id].extras.pop(name)
    for (item_type, name, tag), ids in plan.clear_tags.items():
        for row_id in ids:
            snapshot.items[row_id].extras[name].remove(tag)
            if not snapshot.items[row_id].extras[name]:
                snapshot.items[row_id].extras.pop(name)
    assert plan_for(snapshot).call_count() == 0


def test_a_row_that_is_skipped_gets_no_clear_call():
    skipped = track(f"{F1980}/03 - c.flac", date="19xx", number="03")
    expected = expected_of(TRACKS + [skipped])
    snapshot = right_snapshot(expected_of())
    snapshot.items[900] = lc.PlexItem(900, TRACK_TYPE, 10, "c", "c", path=skipped.path, extras={"summary": ["x"]})
    assert plan_for(snapshot, expected).call_count() == 0


def test_a_row_that_holds_two_folders_gets_no_album_fill():
    snapshot = right_snapshot()
    track_row(snapshot, f"{F2000}/Disc 1/01 - a.flac").parent_id = 10
    snapshot.items[10].year, snapshot.items[10].date = None, ""
    plan = plan_for(snapshot)
    assert (ALBUM_TYPE, "1980-01-01") not in plan.dates


def test_the_number_of_calls_counts_batches_and_single_sort_titles():
    plan = lc.FillPlan()
    plan.dates[(TRACK_TYPE, "1980-01-01")] = list(range(101))
    plan.sort_titles = [(TRACK_TYPE, 1, "a"), (TRACK_TYPE, 2, "b")]
    assert plan.call_count() == 4


def test_the_counts_of_a_fill_plan_are_by_item_and_row_of_the_report():
    plan = lc.FillPlan()
    plan.dates[(lc.TRACK_TYPE, "1999-01-01")] += [3, 4]
    plan.dates[(lc.ALBUM_TYPE, "1999-01-01")] += [2]
    plan.genres[(lc.TRACK_TYPE, ("Rock",))] += [3]
    plan.genres_removed.append((lc.TRACK_TYPE, "Jazz", [3]))
    plan.genres_removed.append((lc.ARTIST_TYPE, "Jazz", [1]))
    plan.track_artists["Band"] += [3, 4]
    plan.sort_titles.append((lc.TRACK_TYPE, 3, "The Song"))
    plan.locks[lc.ALBUM_TYPE] += [2]
    plan.clear_values[(lc.ALBUM_TYPE, "summary")] += [2]
    plan.clear_values[(lc.ALBUM_TYPE, "thumb")] += [2]
    plan.clear_values[(lc.ARTIST_TYPE, "banner")] += [1]
    plan.clear_tags[(lc.TRACK_TYPE, "mood", "Calm")] += [3]
    plan.clear_tags[(lc.TRACK_TYPE, "mood", "Warm")] += [3, 4]
    assert lc.fill_counts(plan) == {
        "track_date": 2, "album_date": 1, "track_genres": 1, "artist_genres": 1, "track_artist": 2,
        "sort_title_track": 1, "lock": 1, "clear_summary": 1, "clear_picture": 2, "clear_mood": 2,
    }


def test_a_plan_with_no_call_has_no_count():
    assert lc.fill_counts(lc.FillPlan()) == {}


################################################################################
### Locks off
################################################################################

def plan_off(snapshot, expected=None):
    expected = expected or expected_of()
    return lc.plan_fill(snapshot, expected, lc.match_tracks(snapshot, expected), lock_fields=False)


def test_with_locks_off_a_right_value_that_is_not_locked_needs_no_call():
    snapshot = right_snapshot()
    for item in snapshot.items.values():
        item.locked = set()
    plan = plan_off(snapshot)
    assert plan.call_count() == 0 and not plan.locks and not plan.unlocks


def test_with_locks_on_the_same_state_needs_locks():
    snapshot = right_snapshot()
    for item in snapshot.items.values():
        item.locked = set()
    assert plan_for(snapshot).locks


def test_with_locks_off_a_right_value_that_is_locked_needs_one_unlock_for_its_fields():
    snapshot = right_snapshot()
    album = next(item for item in snapshot.items.values() if item.item_type == ALBUM_TYPE)
    for item in snapshot.items.values():
        item.locked = set()
    album.locked = {"originallyAvailableAt", "year", "parentIndex"}
    plan = plan_off(snapshot)
    assert dict(plan.unlocks) == {(ALBUM_TYPE, ("originallyAvailableAt", "parentIndex", "year")): [album.row_id]}
    assert not plan.dates and not plan.locks
    client = RecordingClient()
    assert lc.apply_fill(client, 10, plan) == 1
    assert client.calls == [("lock", ALBUM_TYPE, (album.row_id,), ("originallyAvailableAt.locked", "parentIndex.locked", "year.locked"))]


def test_with_locks_off_a_wrong_value_gets_its_value_call_and_the_unlock_comes_last():
    snapshot = right_snapshot()
    track = track_row(snapshot, f"{F1980}/01 - a.flac")
    track.date, track.year = "1999-01-01", 1999
    plan = plan_off(snapshot)
    assert plan.dates == {(TRACK_TYPE, "1980-01-01"): [track.row_id]}
    client = RecordingClient()
    lc.apply_fill(client, 10, plan)
    assert client.calls[0][0] == "date" and client.calls[-1][0] == "lock"


def test_with_locks_off_a_second_plan_on_a_state_that_holds_no_lock_is_empty():
    snapshot = scanned_snapshot()
    plan = plan_off(snapshot)
    client = RecordingClient()
    lc.apply_fill(client, 10, plan)
    # The server applies the calls: the values are right and nothing is locked.
    right = right_snapshot()
    for item in right.items.values():
        item.locked = set()
    assert plan_off(right).call_count() == 0


def test_fill_counts_name_the_unlock_row():
    snapshot = right_snapshot()
    for item in snapshot.items.values():
        item.locked = set()
    snapshot.items[1].locked = {"title"}
    counts = lc.fill_counts(plan_off(snapshot))
    assert counts["unlock"] == 1 and "lock" not in counts

################################################################################
### The read of a library through the API, one page at a time
################################################################################

class PagedServer:
    """A stand-in for the Plex client: a library of artists, albums, and tracks that is answered like the API.

    Every answer carries a padding text (about 4 KiB, different for each answer), as the answers of Plex are large.
    """

    def __init__(self, tracks: int) -> None:
        self.tracks = tracks
        self.rows = {
            ARTIST_TYPE: [(1000 + 1, 0)],
            ALBUM_TYPE: [(2000 + 1, 1001)],
            TRACK_TYPE: [(10000 + number, 2001) for number in range(tracks)],
        }
        self.container_calls = 0

    def answer(self, row_id: int, item_type: int, parent_id: int, padding: bool = True) -> dict:
        item = {
            "ratingKey": str(row_id), "parentRatingKey": str(parent_id), "title": f"title {row_id}", "index": row_id % 50,
            "Genre": [{"tag": "Rock"}],
        }
        if padding:
            item["padding"] = f"{row_id} " + "x" * 4000
        if item_type == TRACK_TYPE:
            item["Media"] = [{"Part": [{"file": f"/volume1/TheLibrary/Audio/Lossless/Rock/Band/[1999] Hits/{row_id}.flac"}]}]
            item["Field"] = [{"name": "title", "locked": True}]
        return item

    def get_container(self, path, params=None, timeout=30):
        self.container_calls += 1
        if path.startswith("/library/sections/"):
            rows = self.rows[params["type"]]
            start, size = params["X-Plex-Container-Start"], params["X-Plex-Container-Size"]
            return {
                "totalSize": len(rows),
                "Metadata": [self.answer(row_id, params["type"], parent) for row_id, parent in rows[start:start + size]],
            }
        wanted = {int(part) for part in path.rsplit("/", 1)[1].split(",")}
        found = [
            self.answer(row_id, item_type, parent)
            for item_type, rows in self.rows.items() for row_id, parent in rows if row_id in wanted
        ]
        return {"Metadata": found}


def make_paged_client(tracks: int):
    """A client of the paged stand-in (the real methods of the client, with its get_container replaced)."""
    from plex_api import PlexClient
    server = PagedServer(tracks)
    client = PlexClient("http://127.0.0.1:1", "FAKE-TOKEN-0123456789")
    client.get_container = server.get_container
    return client, server


def read_snapshot_with_all_answers_in_memory(client, section, library):
    """The read of the library as it was before: all list answers, then all answers by id, then the items."""
    snapshot = lc.Snapshot(section)
    for item_type in (ARTIST_TYPE, ALBUM_TYPE, TRACK_TYPE):
        listed = []
        while True:
            container = client.get_container(
                f"/library/sections/{section}/all",
                {"type": item_type, "X-Plex-Container-Start": len(listed), "X-Plex-Container-Size": 1000},
            )
            page = list(container["Metadata"])
            listed.extend(page)
            if not page or len(listed) >= container["totalSize"]:
                break
        ids = [int(item["ratingKey"]) for item in listed]
        answers = []
        for start in range(0, len(ids), 50):
            answers.extend(client.get_container("/library/metadata/" + ",".join(str(row_id) for row_id in ids[start:start + 50]))["Metadata"])
        for item in answers:
            plex_item = lc.read_item_from_answer(item, item_type, library)
            if plex_item.locked is None:
                plex_item.locked = set()
            snapshot.items[plex_item.row_id] = plex_item
    return snapshot


def test_the_page_by_page_read_gives_the_snapshot_of_the_read_with_all_answers_in_memory():
    client, _ = make_paged_client(2500)
    streamed = lc.read_snapshot_from_server(client, 10, "lossless")
    reference = read_snapshot_with_all_answers_in_memory(client, 10, "lossless")
    assert len(streamed.items) == 2502
    assert streamed.items == reference.items


def test_the_page_by_page_read_needs_far_less_memory_than_the_read_with_all_answers_in_memory():
    import tracemalloc
    client, _ = make_paged_client(2500)

    def peak_of(function):
        tracemalloc.start()
        try:
            function()
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    streamed = peak_of(lambda: lc.read_snapshot_from_server(client, 10, "lossless"))
    held = peak_of(lambda: read_snapshot_with_all_answers_in_memory(client, 10, "lossless"))
    assert streamed < held / 3
    # The bound that the page-by-page read keeps: one page of 1,000 answers of about 4 KiB, with its answers by id.
    assert streamed < 20 * 1024 * 1024


def test_the_read_sends_one_list_request_for_each_page_and_one_request_for_each_batch_of_50_ids():
    client, server = make_paged_client(120)
    lc.read_snapshot_from_server(client, 10, "lossless")
    # Artists: 1 list and 1 batch. Albums: 1 list and 1 batch. Tracks: 1 list and 3 batches (120 ids).
    assert server.container_calls == 2 + 2 + 4
