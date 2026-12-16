################################################################################
### test_plex_sql.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_sql.py, on a small database file with the tables of Plex
### that the step uses and eight triggers like the ones of Plex. The triggers
### write to an ordinary table here. The real full-text tables cannot be written
### by standard SQLite, so the test of the real trigger is the test on plex-test.
################################################################################

import sqlite3
from pathlib import Path

import pytest

import plex_sql
from plex_sql import Separation

from conftest import build_database

LIBRARY = "/volume1/TheLibrary/Audio/Lossless/"
ARTIST, ALBUM, TRACK = 8, 9, 10

TRIGGERS = [
    "CREATE TRIGGER fts4_metadata_titles_before_update_icu BEFORE UPDATE OF title, title_sort, original_title "
    "ON metadata_items BEGIN DELETE FROM fts_titles WHERE docid = old.rowid; END",
    "CREATE TRIGGER fts4_metadata_titles_before_delete_icu BEFORE DELETE ON metadata_items "
    "BEGIN DELETE FROM fts_titles WHERE docid = old.rowid; END",
    "CREATE TRIGGER fts4_metadata_titles_after_update_icu AFTER UPDATE OF title, title_sort, original_title "
    "ON metadata_items BEGIN INSERT INTO fts_titles(docid, title) VALUES (new.rowid, new.title); END",
    "CREATE TRIGGER fts4_metadata_titles_after_insert_icu AFTER INSERT ON metadata_items "
    "BEGIN INSERT INTO fts_titles(docid, title) VALUES (new.rowid, new.title); END",
    "CREATE TRIGGER fts4_tag_titles_before_update_icu BEFORE UPDATE OF tag ON tags BEGIN SELECT 1; END",
    "CREATE TRIGGER fts4_tag_titles_before_delete_icu BEFORE DELETE ON tags BEGIN SELECT 1; END",
    "CREATE TRIGGER fts4_tag_titles_after_update_icu AFTER UPDATE OF tag ON tags BEGIN SELECT 1; END",
    "CREATE TRIGGER fts4_tag_titles_after_insert_icu AFTER INSERT ON tags BEGIN SELECT 1; END",
]


def connect(path: Path) -> sqlite3.Connection:
    """Open a file with the stand-in for the collation icu_root, which an index of metadata_items uses."""
    connection = sqlite3.connect(path)
    connection.create_collation("icu_root", lambda a, b: (a.casefold() > b.casefold()) - (a.casefold() < b.casefold()))
    return connection


def make_plex_database(path: Path, artists, albums, tracks, taggings=()) -> Path:
    """Build a database with the music tables of Plex.

    Args:
        path: The file
        artists: (id, section, title)
        albums: (id, section, artist id, title)
        tracks: (id, section, album id, file below the library folder, disc, number)
        taggings: (item id, tag id) of genres
    """
    statements = [
        'CREATE TABLE metadata_items (id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, library_section_id integer, '
        'parent_id integer, metadata_type integer, guid varchar(255), title varchar(255), title_sort varchar(255), '
        'hash varchar(255), "index" integer, absolute_index integer, summary text, deleted_at integer)',
        "CREATE INDEX index_title_sort_icu ON metadata_items (title_sort COLLATE icu_root)",
        "CREATE TABLE media_items (id INTEGER PRIMARY KEY, metadata_item_id integer)",
        "CREATE TABLE media_parts (id INTEGER PRIMARY KEY, media_item_id integer, file varchar(255), deleted_at integer)",
        "CREATE TABLE library_sections (id INTEGER PRIMARY KEY, language varchar(255))",
        'CREATE TABLE tags (id INTEGER PRIMARY KEY, tag varchar(255), tag_type integer)',
        'CREATE TABLE taggings (id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, metadata_item_id integer, '
        'tag_id integer, "index" integer, text varchar(255), time_offset integer, end_time_offset integer, '
        'thumb_url varchar(255), created_at integer, extra_data varchar(255))',
        "CREATE TABLE fts_titles (docid INTEGER, title TEXT)",
        "INSERT INTO tags VALUES (1, 'Rock', 1), (2, 'Blues', 1)",
    ]
    for section in sorted({row[1] for row in [*artists, *albums, *tracks]}):
        statements.append(f"INSERT INTO library_sections VALUES ({section}, 'xn')")
    for artist_id, section, title in artists:
        statements.append(
            f"INSERT INTO metadata_items (id, library_section_id, metadata_type, guid, title, title_sort) VALUES "
            f"({artist_id}, {section}, {ARTIST}, 'com.plexapp.agents.none://{artist_id}?lang=xn', '{title}', '{title}')"
        )
    for album_id, section, artist_id, title in albums:
        statements.append(
            f"INSERT INTO metadata_items (id, library_section_id, parent_id, metadata_type, guid, title, title_sort, hash) "
            f"VALUES ({album_id}, {section}, {artist_id}, {ALBUM}, 'com.plexapp.agents.none://{album_id}?lang=xn', "
            f"'{title}', '{title}', 'hash{album_id}')"
        )
    for track_id, section, album_id, file, disc, number in tracks:
        guid = f"com.plexapp.agents.none://{album_id}/{disc}/{number}?lang=xn"
        statements.append(
            f"INSERT INTO metadata_items (id, library_section_id, parent_id, metadata_type, guid, title, title_sort, \"index\") "
            f"VALUES ({track_id}, {section}, {album_id}, {TRACK}, '{guid}', 't{track_id}', 't{track_id}', {number})"
        )
        statements.append(f"INSERT INTO media_items VALUES ({track_id}, {track_id})")
        statements.append(f"INSERT INTO media_parts (id, media_item_id, file) VALUES ({track_id}, {track_id}, '{LIBRARY}{file}')")
    for item_id, tag_id in taggings:
        statements.append(f"INSERT INTO taggings (metadata_item_id, tag_id, \"index\") VALUES ({item_id}, {tag_id}, 0)")
    statements.extend(TRIGGERS)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    connection = connect(path)
    for statement in statements:
        connection.execute(statement)
    # The inserts above fired the triggers for the rows. Start from a clean search table.
    connection.execute("DELETE FROM fts_titles")
    connection.commit()
    connection.close()
    return path


A = "Rock/Rock/Band/[1980] Hits"          # the older folder, 2 tracks
B = "Rock/Rock/Band/[2000] Hits"          # the newer folder, 3 tracks
C = "Rock/Rock/Band/[2010] Hits"          # a third folder


def mixed_database(tmp_path, taggings=()) -> Path:
    """Artist 1 has album row 10 that holds folders A (2 tracks) and B (3 tracks), and a row 11 that holds only folder A."""
    return make_plex_database(
        tmp_path / "library.db",
        artists=[(1, 10, "Band")],
        albums=[(10, 10, 1, "Hits"), (11, 10, 1, "Hits")],
        tracks=[
            (20, 10, 10, f"{A}/01 - a.flac", -1, 1), (21, 10, 10, f"{A}/02 - b.flac", -1, 2),
            (22, 10, 10, f"{B}/01 - a.flac", -1, 1), (23, 10, 10, f"{B}/02 - b.flac", -1, 2),
            (24, 10, 10, f"{B}/03 - c.flac", -1, 3),
            (25, 10, 11, f"{A}/03 - c.flac", -1, 3),
        ],
        taggings=taggings,
    )


def run_separation(path, section=10, library="lossless"):
    connection = plex_sql.open_writable_database(path)
    try:
        separations = plex_sql.plan_separations(connection, section, library)
        plex_sql.separate_albums(connection, separations)
    finally:
        connection.close()
    return separations


def read(path, query, *arguments):
    connection = connect(path)
    try:
        return connection.execute(query, arguments).fetchall()
    finally:
        connection.close()

################################################################################
### Plan
################################################################################

def test_the_folder_with_the_most_tracks_keeps_the_row_and_the_others_go(tmp_path):
    connection = plex_sql.open_writable_database(mixed_database(tmp_path))
    separations = plex_sql.plan_separations(connection, 10, "lossless")
    assert [(s.folder, s.old_row, s.new_row, s.tracks) for s in separations] == [(A, 10, 11, [20, 21])]
    assert (separations[0].artist, separations[0].title, separations[0].library, separations[0].section) == (
        "Band", "Hits", "lossless", 10,
    )


def test_a_tie_goes_to_the_folder_whose_path_sorts_first(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits")],
        [(20, 10, 10, f"{B}/01 - a.flac", -1, 1), (21, 10, 10, f"{A}/01 - a.flac", -1, 1)],
    )
    connection = plex_sql.open_writable_database(path)
    assert [(s.folder, s.tracks) for s in plex_sql.plan_separations(connection, 10, "lossless")] == [(B, [20])]


def test_a_folder_that_has_a_row_of_its_own_goes_to_that_row(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits"), (11, 10, 1, "Hits")],
        [
            (20, 10, 10, f"{B}/01 - a.flac", -1, 1), (21, 10, 10, f"{B}/02 - b.flac", -1, 2),
            (22, 10, 10, f"{A}/03 - c.flac", -1, 3),
            (23, 10, 11, f"{A}/01 - a.flac", -1, 1),
        ],
    )
    connection = plex_sql.open_writable_database(path)
    separations = plex_sql.plan_separations(connection, 10, "lossless")
    assert [(s.folder, s.old_row, s.new_row, s.tracks) for s in separations] == [(A, 10, 11, [22])]


def test_rows_that_hold_one_folder_each_need_no_separation(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits"), (11, 10, 1, "Hits")],
        [(20, 10, 10, f"{A}/01 - a.flac", -1, 1), (21, 10, 11, f"{B}/01 - a.flac", -1, 1)],
    )
    assert plex_sql.plan_separations(plex_sql.open_writable_database(path), 10, "lossless") == []


def test_a_disc_folder_belongs_to_the_album_folder_above_it(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits")],
        [
            (20, 10, 10, f"{A}/Disc 1/01 - a.flac", 1, 1), (21, 10, 10, f"{A}/Disc 2/01 - a.flac", 2, 1),
        ],
    )
    assert plex_sql.plan_separations(plex_sql.open_writable_database(path), 10, "lossless") == []


def test_two_folders_that_need_a_new_row_get_one_new_row_each(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits")],
        [
            (20, 10, 10, f"{A}/01 - a.flac", -1, 1), (21, 10, 10, f"{B}/02 - a.flac", -1, 2),
            (22, 10, 10, f"{B}/03 - a.flac", -1, 3), (23, 10, 10, f"{B}/04 - a.flac", -1, 4),
            (24, 10, 10, f"{C}/05 - a.flac", -1, 5), (25, 10, 10, f"{C}/06 - a.flac", -1, 6),
        ],
    )
    separations = run_separation(path)
    assert sorted(s.folder for s in separations) == [A, C]
    assert all(s.created for s in separations)
    assert len({s.new_row for s in separations}) == 2
    assert plex_sql.plan_separations(plex_sql.open_writable_database(path), 10, "lossless") == []


def test_rows_of_another_section_or_artist_or_title_are_not_mixed_together(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band"), (2, 10, "Other")],
        [(10, 10, 1, "Hits"), (11, 10, 2, "Hits"), (12, 8, 1, "Hits")],
        [
            (20, 10, 10, f"{A}/01 - a.flac", -1, 1), (21, 10, 11, f"{B}/01 - a.flac", -1, 1),
            (22, 8, 12, f"{C}/01 - a.flac", -1, 1),
        ],
    )
    assert plex_sql.plan_separations(plex_sql.open_writable_database(path), 10, "lossless") == []


def test_a_mixed_row_whose_main_folder_has_a_lower_row_is_an_error(tmp_path):
    # Row 10 holds only A. Row 11 holds A (2 tracks) and B (1 track): its main folder A has the lower row 10.
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits"), (11, 10, 1, "Hits")],
        [
            (20, 10, 10, f"{A}/01 - a.flac", -1, 1),
            (21, 10, 11, f"{A}/02 - b.flac", -1, 2), (22, 10, 11, f"{A}/03 - c.flac", -1, 3),
            (23, 10, 11, f"{B}/01 - a.flac", -1, 1),
        ],
    )
    with pytest.raises(ValueError, match="would be left without a track"):
        plex_sql.plan_separations(plex_sql.open_writable_database(path), 10, "lossless")

################################################################################
### Edit
################################################################################

def test_the_tracks_of_the_folder_move_to_a_new_row_with_new_guids(tmp_path):
    path = mixed_database(tmp_path)
    separations = run_separation(path)
    new_row = separations[0].new_row
    assert separations[0].created is False and new_row == 11
    assert read(path, "SELECT parent_id, guid FROM metadata_items WHERE id IN (20, 21) ORDER BY id") == [
        (11, "com.plexapp.agents.none://11/-1/1?lang=xn"), (11, "com.plexapp.agents.none://11/-1/2?lang=xn"),
    ]
    assert read(path, "SELECT parent_id FROM metadata_items WHERE id IN (22, 23, 24)") == [(10,)] * 3


def test_a_new_row_is_a_copy_with_its_own_id_guid_hash_and_genres_and_the_trigger_is_back(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits")],
        [
            (20, 10, 10, f"{A}/01 - a.flac", -1, 1),
            (21, 10, 10, f"{B}/01 - a.flac", -1, 1), (22, 10, 10, f"{B}/02 - b.flac", -1, 2),
        ],
        taggings=[(10, 1), (10, 2)],
    )
    triggers_before = read(path, "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' ORDER BY name")
    separations = run_separation(path)
    new_row = separations[0].new_row
    assert separations[0].created is True and new_row == 23
    row = read(path, "SELECT parent_id, metadata_type, library_section_id, title, title_sort, guid, hash "
                     "FROM metadata_items WHERE id = ?", new_row)[0]
    assert row[:5] == (1, ALBUM, 10, "Hits", "Hits")
    assert row[5] == f"com.plexapp.agents.none://{new_row}?lang=xn"
    import hashlib
    assert row[6] == hashlib.sha1(row[5].encode()).hexdigest() and row[6] != "hash10"
    assert read(path, "SELECT tag_id FROM taggings WHERE metadata_item_id = ? ORDER BY tag_id", new_row) == [(1,), (2,)]
    assert read(path, "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' ORDER BY name") == triggers_before
    # The insert trigger was dropped while the row was made, so no search entry exists for the new row.
    assert read(path, "SELECT docid FROM fts_titles WHERE docid = ?", new_row) == []


def test_the_move_of_a_track_fires_no_trigger_and_changes_only_the_parent_and_the_guid(tmp_path):
    path = mixed_database(tmp_path)
    before = read(path, "SELECT id, title, title_sort, \"index\" FROM metadata_items WHERE metadata_type = 10 ORDER BY id")
    run_separation(path)
    assert read(path, "SELECT id, title, title_sort, \"index\" FROM metadata_items WHERE metadata_type = 10 ORDER BY id") == before
    assert read(path, "SELECT COUNT(*) FROM fts_titles") == [(0,)]


def test_a_second_run_finds_nothing_and_changes_nothing(tmp_path):
    path = mixed_database(tmp_path)
    run_separation(path)
    snapshot = read(path, "SELECT id, parent_id, guid FROM metadata_items ORDER BY id")
    assert run_separation(path) == []
    assert read(path, "SELECT id, parent_id, guid FROM metadata_items ORDER BY id") == snapshot


def test_a_guid_that_already_exists_rolls_everything_back(tmp_path):
    path = mixed_database(tmp_path)
    connection = connect(path)
    # Another track already has the guid that track 20 would get in row 11.
    connection.execute("UPDATE metadata_items SET guid = 'com.plexapp.agents.none://11/-1/1?lang=xn' WHERE id = 25")
    connection.commit()
    connection.close()
    before = read(path, "SELECT id, parent_id, guid FROM metadata_items ORDER BY id")
    with pytest.raises(ValueError, match="held by more than one track"):
        run_separation(path)
    assert read(path, "SELECT id, parent_id, guid FROM metadata_items ORDER BY id") == before


def test_a_failure_after_a_row_was_made_removes_the_row_and_keeps_the_trigger(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits")],
        [(20, 10, 10, f"{A}/01 - a.flac", -1, 1), (21, 10, 10, f"{B}/01 - a.flac", -1, 1), (22, 10, 10, f"{B}/02 - b.flac", -1, 2)],
    )
    connection = connect(path)
    connection.execute("UPDATE metadata_items SET guid = 'broken' WHERE id = 20")
    connection.commit()
    connection.close()
    triggers = read(path, "SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY name")
    with pytest.raises(ValueError, match="no guid of the form"):
        run_separation(path)
    assert read(path, "SELECT COUNT(*) FROM metadata_items WHERE metadata_type = 9") == [(1,)]
    assert read(path, "SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY name") == triggers


def test_a_database_without_the_insert_trigger_cannot_make_a_row(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits")],
        [(20, 10, 10, f"{A}/01 - a.flac", -1, 1), (21, 10, 10, f"{B}/01 - a.flac", -1, 1), (22, 10, 10, f"{B}/02 - b.flac", -1, 2)],
    )
    connection = connect(path)
    connection.execute("DROP TRIGGER fts4_metadata_titles_after_insert_icu")
    connection.commit()
    connection.close()
    with pytest.raises(ValueError, match="no trigger fts4_metadata_titles_after_insert_icu"):
        run_separation(path)

################################################################################
### Checks of the edited file
################################################################################

def expected_after(path, created=0):
    connection = plex_sql.open_writable_database(path)
    counts = plex_sql.count_rows(connection)
    connection.close()
    counts[(10, ALBUM)] += created
    return counts


def test_the_checks_pass_on_a_file_that_was_edited_right(tmp_path):
    path = mixed_database(tmp_path)
    expected = plex_sql.count_rows(plex_sql.open_writable_database(path))
    run_separation(path)
    assert plex_sql.check_edited_database(path, {"lossless": 10}, expected) == []


def test_the_checks_name_every_problem(tmp_path):
    path = mixed_database(tmp_path)
    expected = plex_sql.count_rows(plex_sql.open_writable_database(path))
    # The file is not edited, so row 10 still holds two folders. Also: an empty album, an orphan track, a missing trigger.
    connection = connect(path)
    connection.execute("INSERT INTO metadata_items (id, library_section_id, parent_id, metadata_type, guid, title) VALUES (90, 10, 1, 9, 'g', 'Empty')")
    connection.execute("UPDATE metadata_items SET parent_id = 999 WHERE id = 25")
    connection.execute("DROP TRIGGER fts4_tag_titles_after_insert_icu")
    connection.commit()
    connection.close()
    problems = plex_sql.check_edited_database(path, {"lossless": 10}, expected)
    text = " | ".join(problems)
    assert "Album row 90 has no track" in text
    assert "1 album row(s) hold more than one album folder" in text
    assert "1 track(s) have no album row of their own section" in text
    assert "7 triggers" in text
    assert "Section 10 type 9: 3 rows, expected 2" in text


def test_rows_without_a_section_are_counted_and_do_not_break_the_checks(tmp_path):
    path = mixed_database(tmp_path)
    connection = connect(path)
    connection.execute("INSERT INTO metadata_items (id, library_section_id, parent_id, metadata_type, guid, title) VALUES (91, NULL, NULL, 12, 'c', 'A collection')")
    connection.commit()
    connection.close()
    expected = plex_sql.count_rows(plex_sql.open_writable_database(path))
    assert expected[(None, 12)] == 1
    run_separation(path)
    assert plex_sql.check_edited_database(path, {"lossless": 10}, expected) == []
    expected[(None, 12)] = 2
    assert any("Section None type 12" in problem for problem in plex_sql.check_edited_database(path, {"lossless": 10}, expected))


def test_a_count_that_changed_in_another_section_is_a_problem(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band"), (2, 3, "Movie person")], [(10, 10, 1, "Hits")],
        [(20, 10, 10, f"{A}/01 - a.flac", -1, 1)],
    )
    expected = plex_sql.count_rows(plex_sql.open_writable_database(path))
    connection = connect(path)
    connection.execute("DELETE FROM metadata_items WHERE id = 2")
    connection.commit()
    connection.close()
    assert plex_sql.check_edited_database(path, {"lossless": 10}, expected) == [
        "Section 3 type 8: 0 rows, expected 1",
    ]


def test_the_count_of_rows_is_by_section_and_type(tmp_path):
    path = mixed_database(tmp_path)
    assert plex_sql.count_rows(plex_sql.open_writable_database(path)) == {(10, ARTIST): 1, (10, ALBUM): 2, (10, TRACK): 6}


def test_a_database_file_that_is_not_there_is_refused(tmp_path):
    with pytest.raises(FileNotFoundError):
        plex_sql.open_writable_database(tmp_path / "missing.db")


def test_the_collation_icu_root_is_available_to_the_connection(tmp_path):
    path = mixed_database(tmp_path)
    connection = plex_sql.open_writable_database(path)
    assert connection.execute("SELECT 'a' < 'B' COLLATE icu_root").fetchone() == (1,)

################################################################################
### Delete the play state of the music and the rows without an item
################################################################################

MUSIC = [10]
OTHER = 30


def delete_databases(tmp_path) -> tuple[Path, Path]:
    """Build a library database and a blobs database for the delete step.

    Section 10 is music (artist 1, album 10, tracks 20 and 21). Section 30 is another library (artist 2,
    album 31, track 40). Item 999 does not exist.
    """
    library = make_plex_database(
        tmp_path / "delete.db",
        artists=[(1, 10, "Band"), (2, OTHER, "Other")],
        albums=[(10, 10, 1, "Hits"), (31, OTHER, 2, "Elsewhere")],
        tracks=[(20, 10, 10, "a/01 - a.flac", -1, 1), (21, 10, 10, "a/02 - b.flac", -1, 2), (40, OTHER, 31, "b/01 - a.flac", -1, 1)],
        taggings=[(20, 1), (40, 2), (999, 1)],
    )
    # The guids of the tracks 20, 21 and 40, as make_plex_database builds them.
    guids = {20: "10/-1/1", 21: "10/-1/2", 40: "31/-1/1"}
    guid = {item: f"com.plexapp.agents.none://{path}?lang=xn" for item, path in guids.items()}
    connection = connect(library)
    statements = [
        "CREATE TABLE metadata_item_settings (id INTEGER PRIMARY KEY, guid varchar(255), account_id integer, view_count integer)",
        "CREATE TABLE metadata_item_views (id INTEGER PRIMARY KEY, library_section_id integer, guid varchar(255))",
        "CREATE TABLE play_queues (id INTEGER PRIMARY KEY, client_identifier varchar(255))",
        "CREATE TABLE play_queue_items (id INTEGER PRIMARY KEY, play_queue_id integer, metadata_item_id integer)",
        "CREATE TABLE media_streams (id INTEGER PRIMARY KEY, media_item_id integer, media_part_id integer)",
        # The play state: music items (delete), an item of another library (stay), an item that does not exist
        # (delete), and a row whose guid is not of the music form (stay).
        f"INSERT INTO metadata_item_settings (guid, view_count) VALUES ('{guid[20]}', 3), ('{guid[21]}', 1)",
        f"INSERT INTO metadata_item_settings (guid, view_count) VALUES ('{guid[40]}', 5)",
        "INSERT INTO metadata_item_settings (guid, view_count) VALUES ('com.plexapp.agents.none://999?lang=xn', 2)",
        "INSERT INTO metadata_item_settings (guid, view_count) VALUES ('local://show-1', 4)",
        f"INSERT INTO metadata_item_views (library_section_id, guid) VALUES (10, '{guid[20]}'), (10, '{guid[21]}')",
        f"INSERT INTO metadata_item_views (library_section_id, guid) VALUES ({OTHER}, '{guid[40]}'), (NULL, 'x')",
        "INSERT INTO play_queues (id) VALUES (1), (2), (3), (4), (5)",
        # Queue 1 holds a music item and an item of another library: it stays with one item. Queue 2 holds only
        # music items. Queue 3 holds an item that does not exist. Queue 4 holds an item of another library and a
        # row without an item. Queue 5 holds no item.
        "INSERT INTO play_queue_items (play_queue_id, metadata_item_id) VALUES (1, 20), (1, 40), (2, 21), (3, 999), (4, 40), (4, NULL)",
        "INSERT INTO media_items VALUES (500, 999)",
        "INSERT INTO media_parts (id, media_item_id, file) VALUES (500, 500, 'x'), (501, 777, 'y')",
        "INSERT INTO media_streams VALUES (600, 20, 20), (601, 500, 500), (602, 20, 777), (603, 40, 40)",
    ]
    for statement in statements:
        connection.execute(statement)
    connection.commit()
    connection.close()
    blobs = tmp_path / "blobs.db"
    blobs.unlink(missing_ok=True)
    connection = connect(blobs)
    connection.execute("CREATE TABLE blobs (id INTEGER PRIMARY KEY, linked_id integer, linked_type varchar(255), blob BLOB)")
    connection.execute(
        "INSERT INTO blobs (linked_id, linked_type, blob) VALUES (600, 'media_stream', x'01'), (601, 'media_stream', x'02'), "
        "(602, 'media_stream', x'03'), (603, 'media_stream', x'04'), (12345, 'media_stream', x'05'), (601, 'metadata_item', x'06')"
    )
    connection.commit()
    connection.close()
    return library, blobs


def table_count(path, table, where="1"):
    return read(path, f"SELECT COUNT(*) FROM {table} WHERE {where}")[0][0]


def run_delete(library, music=None):
    connection = plex_sql.open_writable_database(library)
    try:
        return plex_sql.delete_rows(connection, music or MUSIC)
    finally:
        connection.close()


def test_the_dry_run_counts_what_the_step_deletes(tmp_path):
    library, _ = delete_databases(tmp_path)
    connection = plex_sql.open_writable_database(library)
    counted = plex_sql.count_deletions(connection, MUSIC)
    connection.close()
    assert counted == plex_sql.Deletions(
        settings=3, views=2, play_queue_items=3, play_queues=2, taggings=1, media_items=1, media_parts=2, media_streams=2,
    )
    assert run_delete(library) == counted


def test_the_play_state_of_music_goes_and_the_play_state_elsewhere_stays(tmp_path):
    library, _ = delete_databases(tmp_path)
    run_delete(library)
    assert [row[0] for row in read(library, "SELECT guid FROM metadata_item_settings ORDER BY id")] == [
        "com.plexapp.agents.none://31/-1/1?lang=xn", "local://show-1",
    ]
    assert [row[0] for row in read(library, "SELECT library_section_id FROM metadata_item_views ORDER BY id")] == [OTHER, None]


def test_a_play_queue_goes_when_the_step_empties_it_and_stays_otherwise(tmp_path):
    library, _ = delete_databases(tmp_path)
    run_delete(library)
    # Queue 1 keeps item 40, queue 4 keeps its two rows, and queue 5 was empty before and stays.
    assert [row[0] for row in read(library, "SELECT id FROM play_queues ORDER BY id")] == [1, 4, 5]
    assert read(library, "SELECT play_queue_id, metadata_item_id FROM play_queue_items ORDER BY id") == [(1, 40), (4, 40), (4, None)]


def test_taggings_and_media_rows_without_an_item_go(tmp_path):
    library, _ = delete_databases(tmp_path)
    run_delete(library)
    assert read(library, "SELECT metadata_item_id, tag_id FROM taggings ORDER BY id") == [(20, 1), (40, 2)]
    assert [row[0] for row in read(library, "SELECT id FROM media_items ORDER BY id")] == [20, 21, 40]
    assert [row[0] for row in read(library, "SELECT id FROM media_parts ORDER BY id")] == [20, 21, 40]
    assert [row[0] for row in read(library, "SELECT id FROM media_streams ORDER BY id")] == [600, 603]


def test_the_items_and_the_triggers_are_not_touched(tmp_path):
    library, _ = delete_databases(tmp_path)
    before = plex_sql.count_rows(plex_sql.open_writable_database(library))
    run_delete(library)
    assert plex_sql.count_rows(plex_sql.open_writable_database(library)) == before
    assert table_count(library, "sqlite_master", "type = 'trigger'") == 8


def test_a_second_run_counts_and_deletes_nothing(tmp_path):
    library, _ = delete_databases(tmp_path)
    run_delete(library)
    connection = plex_sql.open_writable_database(library)
    assert plex_sql.count_deletions(connection, MUSIC) == plex_sql.Deletions()
    connection.close()
    assert run_delete(library) == plex_sql.Deletions()


def test_a_music_section_that_is_not_selected_keeps_its_play_state(tmp_path):
    library, _ = delete_databases(tmp_path)
    deleted = run_delete(library, [OTHER])
    assert deleted.views == 1
    assert table_count(library, "metadata_item_views", "library_section_id = 10") == 2


def test_a_failure_in_the_step_changes_nothing(tmp_path):
    library, _ = delete_databases(tmp_path)
    connection = connect(library)
    connection.execute("DROP TABLE media_streams")
    connection.commit()
    connection.close()
    with pytest.raises(sqlite3.OperationalError):
        run_delete(library)
    assert table_count(library, "metadata_item_settings") == 5
    assert table_count(library, "metadata_item_views") == 4
    assert table_count(library, "play_queue_items") == 6


def test_the_checks_pass_after_the_step(tmp_path):
    library, _ = delete_databases(tmp_path)
    connection = plex_sql.open_writable_database(library)
    before = plex_sql.measure(connection, MUSIC)
    deleted = plex_sql.delete_rows(connection, MUSIC)
    assert plex_sql.check_deletions(connection, MUSIC, before, deleted) == []
    connection.close()


def test_the_checks_name_a_row_that_was_deleted_by_mistake_and_a_row_that_is_left(tmp_path):
    library, _ = delete_databases(tmp_path)
    connection = plex_sql.open_writable_database(library)
    before = plex_sql.measure(connection, MUSIC)
    deleted = plex_sql.delete_rows(connection, MUSIC)
    connection.execute("DELETE FROM metadata_item_views WHERE library_section_id = ?", (OTHER,))
    connection.execute("INSERT INTO metadata_item_settings (guid) VALUES ('com.plexapp.agents.none://10/-1/1?lang=xn')")
    problems = plex_sql.check_deletions(connection, MUSIC, before, deleted)
    connection.close()
    assert any("plays of other libraries" in problem for problem in problems)
    assert any("settings" in problem and "left" in problem for problem in problems)


def test_the_blobs_of_streams_that_do_not_exist_go(tmp_path):
    library, blobs = delete_databases(tmp_path)
    connection = plex_sql.open_writable_database(blobs)
    plex_sql.attach_library(connection, library)
    # Before the step, a stream counts as missing when it leads to no item: 601, 602, and the stream 12345 that is not there.
    assert plex_sql.count_orphan_blobs(connection, edited=False) == 3
    run_delete(library)
    assert plex_sql.count_orphan_blobs(connection, edited=True) == 3
    assert plex_sql.delete_orphan_blobs(connection) == 3
    assert plex_sql.count_orphan_blobs(connection, edited=True) == 0
    assert plex_sql.delete_orphan_blobs(connection) == 0
    kept = connection.execute("SELECT linked_id, linked_type FROM blobs ORDER BY id").fetchall()
    connection.close()
    assert kept == [(600, "media_stream"), (603, "media_stream"), (601, "metadata_item")]


def test_a_queue_id_without_a_queue_row_is_not_counted_as_a_queue(tmp_path):
    library, _ = delete_databases(tmp_path)
    connection = plex_sql.open_writable_database(library)
    connection.execute("INSERT INTO play_queue_items (play_queue_id, metadata_item_id) VALUES (77, 20)")
    counted = plex_sql.count_deletions(connection, MUSIC)
    deleted = plex_sql.delete_rows(connection, MUSIC)
    connection.close()
    assert counted.play_queue_items == 4
    assert counted.play_queues == deleted.play_queues == 2


def test_the_views_are_counted_for_each_music_section(tmp_path):
    library, _ = delete_databases(tmp_path)
    connection = plex_sql.open_writable_database(library)
    assert plex_sql.count_views_by_section(connection, [10, OTHER, 99]) == {10: 2, OTHER: 1, 99: 0}
    connection.close()


def test_the_dry_run_counts_the_blobs_from_two_copies_and_changes_no_file(tmp_path):
    library, blobs = delete_databases(tmp_path)
    before = sorted(path.name for path in tmp_path.iterdir())
    assert plex_sql.count_orphan_blobs_in_copies(blobs, library) == 3
    assert sorted(path.name for path in tmp_path.iterdir()) == before


def test_the_blobs_are_edited_and_checked(tmp_path):
    library, blobs = delete_databases(tmp_path)
    run_delete(library)
    assert plex_sql.edit_blobs(blobs, library) == (3, [])
    assert plex_sql.edit_blobs(blobs, library) == (0, [])


def test_the_leftover_check_passes_after_the_step_and_names_what_is_left(tmp_path):
    library, blobs = delete_databases(tmp_path)
    assert len(plex_sql.check_no_leftovers(library, blobs, MUSIC)) == 8
    run_delete(library)
    plex_sql.edit_blobs(blobs, library)
    assert plex_sql.check_no_leftovers(library, blobs, MUSIC) == []

################################################################################
### Duplicate guids at the end of a separation (and not during it)
################################################################################

def test_a_guid_that_clashes_only_until_the_other_track_moves_is_accepted(tmp_path):
    # Row 10 holds folders A (2 tracks) and B (3). Row 11 holds A (2 tracks) and C (1). Track 20 goes to row 11 and
    # gets the guid of track 25 (11/-1/1), which leaves row 11 in the next move.
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits"), (11, 10, 1, "Hits")],
        [
            (20, 10, 10, f"{A}/01 - a.flac", -1, 1), (21, 10, 10, f"{A}/02 - b.flac", -1, 2),
            (22, 10, 10, f"{B}/01 - a.flac", -1, 1), (23, 10, 10, f"{B}/02 - b.flac", -1, 2),
            (24, 10, 10, f"{B}/03 - c.flac", -1, 3),
            (25, 10, 11, f"{C}/01 - a.flac", -1, 1),
            (26, 10, 11, f"{A}/03 - c.flac", -1, 3), (27, 10, 11, f"{A}/04 - d.flac", -1, 4),
        ],
    )
    separations = run_separation(path)
    assert len(separations) == 2
    guids = [row[0] for row in read(path, "SELECT guid FROM metadata_items WHERE metadata_type = 10")]
    assert len(guids) == len(set(guids)) == 8


def test_the_check_names_the_duplicate_guids_and_their_tracks(tmp_path):
    path = mixed_database(tmp_path)
    connection = plex_sql.open_writable_database(path)
    connection.execute("UPDATE metadata_items SET guid = (SELECT guid FROM metadata_items WHERE id = 21) WHERE id = 20")
    with pytest.raises(ValueError, match=r"tracks 20,21|tracks 21,20"):
        plex_sql.check_unique_track_guids(connection, [10])
    connection.close()

################################################################################
### Placeholder guids
################################################################################

def make_placeholders(path, *rows):
    """Give the rows the guid local://<id>."""
    connection = connect(path)
    for row_id in rows:
        connection.execute("UPDATE metadata_items SET guid = ? WHERE id = ?", (f"local://{row_id}", row_id))
    connection.commit()
    connection.close()


def test_a_placeholder_gets_the_final_guid_of_its_kind(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits")],
        [(20, 10, 10, f"{A}/01 - a.flac", 2, 5), (21, 10, 10, f"{A}/02 - b.flac", -1, 6)],
    )
    connection = connect(path)
    connection.execute("UPDATE metadata_items SET absolute_index = NULL WHERE id = 21")
    connection.execute("UPDATE metadata_items SET absolute_index = 2 WHERE id = 20")
    connection.commit()
    connection.close()
    make_placeholders(path, 1, 10, 20, 21)
    connection = plex_sql.open_writable_database(path)
    assert plex_sql.count_placeholder_guids(connection, [10]) == 4
    assert plex_sql.repair_placeholder_guids(connection, [10]) == 4
    assert plex_sql.count_placeholder_guids(connection, [10]) == 0
    connection.close()
    guids = dict(read(path, "SELECT id, guid FROM metadata_items"))
    assert guids[1] == "com.plexapp.agents.none://1?lang=xn"
    assert guids[10] == "com.plexapp.agents.none://10?lang=xn"
    assert guids[20] == "com.plexapp.agents.none://10/2/5?lang=xn"
    assert guids[21] == "com.plexapp.agents.none://10/-1/6?lang=xn"


def test_the_language_of_the_section_is_used_and_a_second_repair_changes_nothing(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band")], [(10, 10, 1, "Hits")],
        [(20, 10, 10, f"{A}/01 - a.flac", -1, 1), (21, 10, 10, f"{A}/02 - b.flac", -1, 2)],
    )
    connection = connect(path)
    connection.execute("UPDATE library_sections SET language = 'en-US' WHERE id = 10")
    connection.commit()
    connection.close()
    make_placeholders(path, 20)
    connection = plex_sql.open_writable_database(path)
    assert plex_sql.repair_placeholder_guids(connection, [10]) == 1
    before = connection.execute("SELECT id, guid FROM metadata_items ORDER BY id").fetchall()
    assert plex_sql.repair_placeholder_guids(connection, [10]) == 0
    assert connection.execute("SELECT id, guid FROM metadata_items ORDER BY id").fetchall() == before
    connection.close()
    assert read(path, "SELECT guid FROM metadata_items WHERE id = 20") == [("com.plexapp.agents.none://10/-1/1?lang=en-US",)]


def test_a_placeholder_track_without_a_track_number_stops_the_repair_and_changes_nothing(tmp_path):
    path = mixed_database(tmp_path)
    make_placeholders(path, 20, 21)
    connection = connect(path)
    connection.execute('UPDATE metadata_items SET "index" = NULL WHERE id = 21')
    connection.commit()
    connection.close()
    before = read(path, "SELECT id, guid FROM metadata_items ORDER BY id")
    connection = plex_sql.open_writable_database(path)
    with pytest.raises(ValueError, match="Track 21 has a placeholder guid and no track number"):
        plex_sql.repair_placeholder_guids(connection, [10])
    connection.close()
    assert read(path, "SELECT id, guid FROM metadata_items ORDER BY id") == before


def test_a_repair_that_would_make_two_guids_the_same_is_rolled_back(tmp_path):
    path = mixed_database(tmp_path)
    # Track 20 and track 25 (row 11) are not in one album, but give track 21 the number of track 20 in row 10.
    connection = connect(path)
    connection.execute('UPDATE metadata_items SET "index" = 1 WHERE id = 21')
    connection.commit()
    connection.close()
    make_placeholders(path, 21)
    before = read(path, "SELECT id, guid FROM metadata_items ORDER BY id")
    connection = plex_sql.open_writable_database(path)
    with pytest.raises(ValueError, match="held by more than one track"):
        plex_sql.repair_placeholder_guids(connection, [10])
    connection.close()
    assert read(path, "SELECT id, guid FROM metadata_items ORDER BY id") == before


def test_only_the_named_sections_are_repaired(tmp_path):
    path = make_plex_database(
        tmp_path / "library.db", [(1, 10, "Band"), (2, 20, "Other")], [(10, 10, 1, "Hits"), (11, 20, 2, "Hits")],
        [(20, 10, 10, f"{A}/01 - a.flac", -1, 1), (21, 20, 11, f"{A}/01 - a.flac", -1, 1)],
    )
    make_placeholders(path, 20, 21)
    connection = plex_sql.open_writable_database(path)
    assert plex_sql.repair_placeholder_guids(connection, [10]) == 1
    connection.close()
    assert read(path, "SELECT guid FROM metadata_items WHERE id = 21") == [("local://21",)]

################################################################################
### The paths of the tracks that a stopped server holds
################################################################################

def test_the_paths_of_the_tracks_are_read_below_the_library_folder_and_deleted_rows_are_left_out(tmp_path):
    path = mixed_database(tmp_path)
    connection = connect(path)
    connection.execute("UPDATE media_parts SET deleted_at = 1 WHERE id = 20")
    connection.execute("UPDATE metadata_items SET deleted_at = 1 WHERE id = 21")
    connection.execute("UPDATE media_parts SET file = '/elsewhere/x.flac' WHERE id = 22")
    connection.commit()
    connection.close()
    paths = plex_sql.read_track_paths(path, 10, "lossless")
    assert paths == {f"{A}/03 - c.flac", f"{B}/02 - b.flac", f"{B}/03 - c.flac"}
