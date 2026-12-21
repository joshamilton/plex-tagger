################################################################################
### test_plex_sql.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_sql.py: the delete of the play state of the music and of
### the rows without an item, run with a standard SQLite on a small Plex library
### database, the counts of a dry run, and the check for leftovers.
################################################################################

import sqlite3

import pytest

import plex_sql
from library_compare import ALBUM_TYPE, ARTIST_TYPE, TRACK_TYPE

from conftest import add_track_file, build_blobs, build_plex_library, plex_row

################################################################################
### A library with play state and rows without an item
################################################################################

def rows_to_delete(connection):
    """Section 10 holds one track (row 3). The rows that the delete removes: the play state of the track, a setting
    of an item that is gone, a view of section 10, a queue item of the track and of an item that is gone, a tagging of
    an item that is gone, a tagging of a tag that is gone, a media item of an item that is gone with its part and its
    stream, and a stream whose part is gone."""
    plex_row(connection, 1, 10, ARTIST_TYPE, None, "Band")
    plex_row(connection, 2, 10, ALBUM_TYPE, 1, "Hits")
    plex_row(connection, 3, 10, TRACK_TYPE, 2, "a", index=1)
    add_track_file(connection, 3, 10, "Rock/Rock/Band/[1980] Hits/01 - a.flac")
    connection.execute("INSERT INTO tags VALUES (1, 'Rock', 1, 0, 0)")
    connection.executescript(
        "INSERT INTO metadata_item_settings (guid) VALUES ('com.plexapp.agents.none://3?lang=xn'), "
        "('com.plexapp.agents.none://999?lang=xn');"
        "INSERT INTO metadata_item_views (library_section_id, guid) VALUES (10, 'x'), (10, 'y');"
        "INSERT INTO play_queues VALUES (1), (2), (3);"
        "INSERT INTO play_queue_items (play_queue_id, metadata_item_id) VALUES (1, 3), (2, 999), (3, 900), (3, 3);"
        "INSERT INTO taggings (metadata_item_id, tag_id, \"index\") VALUES (999, 1, 0), (3, 77, 0), (3, 1, 0);"
        "INSERT INTO media_items VALUES (50, 10, 999);"
        "INSERT INTO media_parts VALUES (50, 50, '/x.flac');"
        "INSERT INTO media_streams VALUES (50, 50, 50), (51, 3, 99);"
    )


@pytest.fixture
def library(tmp_path):
    return build_plex_library(tmp_path / "library.db", rows_to_delete)


def run(path, statements):
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.executescript("BEGIN IMMEDIATE;\n" + ";\n".join(statements) + ";\nCOMMIT;")
    finally:
        connection.close()


def count(path, query):
    connection = sqlite3.connect(path)
    try:
        return connection.execute(query).fetchone()[0]
    finally:
        connection.close()

################################################################################
### Tests
################################################################################

def test_the_counts_of_a_dry_run_name_every_row_that_the_delete_removes(library):
    connection = plex_sql.open_read_only(library)
    try:
        counted = plex_sql.count_deletions(connection, [10])
    finally:
        connection.close()
    assert counted.as_rows() == {
        "delete_settings": 2, "delete_views": 2, "delete_play_queue_items": 3, "delete_play_queues": 2,
        "delete_taggings": 2, "delete_media_items": 1, "delete_media_parts": 1, "delete_media_streams": 2,
        "delete_blobs": 0,
    }
    assert counted.total() == 15


def test_the_delete_removes_those_rows_and_keeps_the_other_section_and_the_tracks(library):
    run(library, plex_sql.deletion_statements([10]))
    connection = plex_sql.open_read_only(library)
    try:
        assert plex_sql.count_deletions(connection, [10]).total() == 0
    finally:
        connection.close()
    # The queue 3 keeps its item of the other section, so it stays.
    assert count(library, "SELECT group_concat(id) FROM play_queues") == "3"
    assert count(library, "SELECT COUNT(*) FROM metadata_item_views WHERE library_section_id = 3") == 1
    assert count(library, "SELECT COUNT(*) FROM metadata_item_settings WHERE guid = 'plex://show/1'") == 1
    assert count(library, "SELECT COUNT(*) FROM taggings WHERE metadata_item_id = 3 AND tag_id = 1") == 1
    assert count(library, "SELECT COUNT(*) FROM media_streams WHERE id = 3") == 1
    assert count(library, "SELECT COUNT(*) FROM media_items WHERE id = 900") == 1


def test_the_blobs_of_streams_that_are_gone_are_counted_before_and_deleted_after(library, tmp_path):
    blobs = build_blobs(tmp_path / "blobs.db", [3, 50, 51, 77])
    # Before the delete, a blob of a stream that leads to no item counts as gone (50 and 51), and so does one of a
    # stream that is not there (77).
    assert plex_sql.count_orphan_blobs(blobs, library, edited=False) == 3
    run(library, plex_sql.deletion_statements([10]))
    assert plex_sql.count_orphan_blobs(blobs, library, edited=True) == 3
    run(blobs, plex_sql.blob_statements(str(library)))
    assert count(blobs, "SELECT group_concat(linked_id) FROM blobs") == "3"
    assert plex_sql.check_no_leftovers(library, blobs, [10]) == []


def test_the_check_for_leftovers_names_each_kind_of_row_that_is_left(library, tmp_path):
    blobs = build_blobs(tmp_path / "blobs.db", [3, 77])
    problems = plex_sql.check_no_leftovers(library, blobs, [10])
    assert "2 row(s) of views are left that must be deleted" in problems
    assert "1 row(s) of blobs are left that must be deleted" in problems


def test_a_read_only_connection_opens_a_file_that_is_not_changed(library):
    before = library.read_bytes()
    connection = plex_sql.open_read_only(library)
    try:
        assert connection.execute("SELECT COUNT(*) FROM metadata_items").fetchone()[0] == 4
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("DELETE FROM metadata_items")
    finally:
        connection.close()
    assert library.read_bytes() == before
