################################################################################
### test_library_compare.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/library_compare.py: the values that the catalog calls for, the
### state of Plex (read from a small database and from answers of the API), and
### the findings.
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


def test_a_skipped_track_is_neither_missing_nor_compared():
    skipped = track(f"{F1980}/03 - c.flac", date="19xx", genre="Jazz", number="03")
    expected = expected_of(TRACKS + [skipped])
    snapshot = right_snapshot(expected_of())
    row = lc.PlexItem(900, TRACK_TYPE, 10, "wrong title", "other sort", path=skipped.path)
    snapshot.items[900] = row
    findings, matched = compare(snapshot, expected)
    assert findings.by_kind == {} and matched.skipped_ids == {900}
    assert all(plex_item.row_id != 900 for plex_item, _ in matched.tracks)


def test_an_album_and_an_artist_that_hold_skipped_tracks_only_are_left_alone():
    skipped = track("Rock/Rock/Solo/[1990] Only/01 - a.flac", artist="Solo", album="Only", date="x", genre="Rock")
    expected = expected_of(TRACKS + [skipped])
    snapshot = right_snapshot(expected_of())
    snapshot.items[70] = lc.PlexItem(70, ARTIST_TYPE, 0, "Solo", "Solo, The")
    snapshot.items[71] = lc.PlexItem(71, ALBUM_TYPE, 70, "Only", "Only Album")
    snapshot.items[72] = lc.PlexItem(72, TRACK_TYPE, 71, "a", "a b", path=skipped.path)
    findings, matched = compare(snapshot, expected)
    assert findings.by_kind == {} and matched.skipped_ids == {70, 71, 72}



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
        'user_square_art_url text, hash text, user_fields text, tags_genre text, added_at integer, deleted_at integer);'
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

def test_a_state_that_is_right_has_no_difference():
    snapshot = right_snapshot()
    findings, matched = compare(snapshot)
    assert findings.by_kind == {}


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
