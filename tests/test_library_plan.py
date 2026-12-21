################################################################################
### test_library_plan.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/library_plan.py: the values and formulas of a row, the choice of
### the rows that are kept, the plan of a repair, and the SQL that applies a plan
### to a small Plex library database (run with a standard SQLite, so without the
### search index and the collation of Plex). After the repair the library must
### equal the catalog, and a second plan must change nothing.
################################################################################

import collections
import hashlib
import sqlite3

import pytest

import library_compare as lc
import library_plan as lp
import plex_sql
from library_compare import ALBUM_TYPE, ARTIST_TYPE, TRACK_TYPE

from conftest import add_track_file, build_blobs, build_plex_library, plex_row
from test_library_compare import track

################################################################################
### Values
################################################################################

def test_a_year_is_january_first_in_seconds_and_negative_before_1970():
    assert lp.year_seconds(1970) == 0
    assert lp.year_seconds(1958) == -378691200
    assert lp.year_seconds(2000) == 946684800


def test_the_hash_of_a_row_is_the_sha1_of_its_guid():
    guid = "com.plexapp.agents.none://12?lang=xn"
    assert lp.item_hash(guid) == hashlib.sha1(guid.encode()).hexdigest()


@pytest.mark.parametrize("text, codes", [("", set()), ("lockedFields=", set()), ("lockedFields=1|2|15", {1, 2, 15})])
def test_the_locks_are_read_from_user_fields(text, codes):
    assert lp.parse_locks(text) == codes


def test_a_user_fields_text_that_holds_more_than_locks_stops_the_plan():
    with pytest.raises(ValueError):
        lp.parse_locks("lockedFields=1&other=2")


def test_the_locks_are_written_in_order_and_no_lock_is_an_empty_text():
    assert lp.locks_text({15, 2, 1}) == "lockedFields=1|2|15"
    assert lp.locks_text(set()) == ""


def test_with_locks_on_every_set_field_and_every_field_that_must_be_empty_is_locked():
    codes = lp.wanted_locks(TRACK_TYPE, True)
    assert {1, 2, 3, 13, 14, 15, 25, 27} <= codes
    assert {lp.LOCK_CODES[name] for name in lc.EMPTY_FIELDS} <= codes
    assert lp.wanted_locks(TRACK_TYPE, False) == set()

################################################################################
### The choice of rows
################################################################################

def test_each_thing_gets_the_row_that_holds_most_of_it_and_a_row_goes_to_one_thing_only():
    wanted = {"a": collections.Counter({1: 3, 2: 1}), "b": collections.Counter({1: 2}), "c": collections.Counter()}
    chosen, new = lp.choose_rows(wanted, {1, 2})
    assert chosen == {"a": 1}
    assert new == ["b", "c"]


def test_a_tie_goes_to_the_lowest_row_id():
    chosen, _ = lp.choose_rows({"a": collections.Counter({7: 2, 3: 2})}, {3, 7})
    assert chosen == {"a": 3}

################################################################################
### A library with every kind of fault
################################################################################

F1980 = "Rock/Rock/Band/[1980] Hits"
F1990 = "Rock/Rock/Band/[1990] More"
FJAZZ = "Jazz/Jazz/Other/[2000] X"

CATALOG = [
    track(f"{F1980}/01 - a.flac", title="a", date="1980", genre="Rock"),
    track(f"{F1980}/02 - b.flac", title="b", date="1985", genre="Blues", number="02"),
    track(f"{F1990}/01 - c.flac", album="More", title="c", date="1990", genre="Rock"),
    track(f"{FJAZZ}/Disc 2/01 - x.flac", artist="Other", album="X", title="x", date="2000", genre="Jazz", disc="2"),
]


def expected():
    return lc.build_expected("lossless", sorted(CATALOG, key=lambda t: t.path))


def faulty_rows(connection):
    """The rows of section 10: one artist row with a wrong name and an empty album row, one album row that holds two
    folders, wrong titles, a wrong number, a value that must be empty, a mood, play state, and a queue."""
    plex_row(connection, 1, 10, ARTIST_TYPE, None, "band", summary="A biography")
    plex_row(connection, 2, 10, ALBUM_TYPE, 1, "Hits", year=1970, originally_available_at=0)
    plex_row(connection, 3, 10, TRACK_TYPE, 2, "A", index=1, original_title="Band")
    plex_row(connection, 4, 10, TRACK_TYPE, 2, "b", index=3, original_title="Band", user_fields="lockedFields=1")
    plex_row(connection, 5, 10, TRACK_TYPE, 2, "c", index=1, original_title="Band")
    plex_row(connection, 6, 10, ARTIST_TYPE, None, "Other")
    plex_row(connection, 7, 10, ALBUM_TYPE, 6, "X", year=2000, originally_available_at=946684800)
    plex_row(connection, 8, 10, TRACK_TYPE, 7, "x", index=1, absolute_index=2, original_title="Other", year=2000,
             originally_available_at=946684800)
    plex_row(connection, 9, 10, ALBUM_TYPE, 1, "Empty")
    for row_id, path in ((3, F1980 + "/01 - a.flac"), (4, F1980 + "/02 - b.flac"), (5, F1990 + "/01 - c.flac"),
                         (8, FJAZZ + "/Disc 2/01 - x.flac")):
        add_track_file(connection, row_id, 10, path)
    connection.execute("INSERT INTO tags VALUES (1, 'rock', 1, 0, 0), (2, 'Calm', 300, 0, 0)")
    connection.execute("INSERT INTO taggings (metadata_item_id, tag_id, \"index\") VALUES (4, 2, 0), (3, 1, 0)")
    connection.execute("INSERT INTO metadata_item_settings (guid) VALUES ('com.plexapp.agents.none://3?lang=xn')")
    connection.execute("INSERT INTO metadata_item_views (library_section_id, guid) VALUES (10, 'x')")
    connection.execute("INSERT INTO play_queues VALUES (1)")
    connection.execute("INSERT INTO play_queue_items (play_queue_id, metadata_item_id) VALUES (1, 3)")


def read(path):
    connection = plex_sql.open_read_only(path)
    try:
        snapshot = lc.read_snapshot_from_database(connection, 10, "lossless")
        sequence = connection.execute("SELECT seq FROM sqlite_sequence WHERE name = 'metadata_items'").fetchone()[0]
    finally:
        connection.close()
    return snapshot, sequence + 1


def apply(path, plan_file, columns, statements=None):
    """Run the statements of a repair with a standard SQLite, in one transaction, as Plex SQLite runs them."""
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        body = statements or (
            lp.apply_statements(str(plan_file), 10, 2000, 999, columns)
            + lp.clear_statements(10, 2000, 999)
            + plex_sql.deletion_statements([10])
        )
        connection.executescript("BEGIN IMMEDIATE;\n" + ";\n".join(body) + ";\nCOMMIT;")
    finally:
        connection.close()


def columns_of(path):
    connection = sqlite3.connect(path)
    try:
        return [row[1] for row in connection.execute("PRAGMA table_info(metadata_items)")]
    finally:
        connection.close()


@pytest.fixture
def faulty_library(tmp_path):
    return build_plex_library(tmp_path / "library.db", faulty_rows)


def test_the_plan_keeps_the_rows_that_fit_makes_the_missing_rows_and_deletes_the_empty_rows(faulty_library):
    snapshot, next_id = read(faulty_library)
    plan = lp.plan_repair(snapshot, expected(), "xn", next_id, lock_fields=True)
    # Row 2 holds two tracks of the 1980 folder, so it stays the album of that folder; the 1990 folder gets a new row.
    assert plan.new_ids == [next_id]
    new = plan.rows[next_id]
    assert (new.item_type, new.titles["title"], new.values["parent_id"]) == (ALBUM_TYPE, "More", 1)
    assert new.values["guid"] == f"com.plexapp.agents.none://{next_id}?lang=xn"
    assert new.added_at == 1005
    assert plan.moved_tracks == 1
    assert plan.deletes == [9]
    assert plan.rows[1].titles["title"] == "Band"
    assert plan.rows[5].values["guid"] == f"com.plexapp.agents.none://{next_id}/-1/1?lang=xn"
    assert plan.rows[8].values["guid"] == "com.plexapp.agents.none://7/2/1?lang=xn"
    assert plan.rows[4].values["index"] == 2
    counts = plan.counts()
    assert counts["new_album"] == 1 and counts["move_track"] == 1 and counts["delete_row"] == 1
    summary = plan.summary_counts({row_id: snapshot.items[row_id].item_type for row_id in plan.deletes})
    # Row 1 is renamed from "band" to "Band", and the empty album row 9 is deleted.
    assert summary["merged_album"] == 1 and summary["merged_artist"] == 0
    assert summary["artist_name"] == 1 and summary["new_album"] == 1 and summary["move_track"] == 1
    assert summary["track_number"] == 1


def test_after_the_repair_the_library_equals_the_catalog_and_a_second_plan_changes_nothing(faulty_library, tmp_path):
    snapshot, next_id = read(faulty_library)
    plan = lp.plan_repair(snapshot, expected(), "xn", next_id, lock_fields=True)
    lp.write_plan_database(plan, tmp_path / "plan.db", 2000)
    apply(faulty_library, tmp_path / "plan.db", columns_of(faulty_library))

    after, next_after = read(faulty_library)
    findings = lc.Findings()
    lc.compare_library(after, expected(), findings)
    assert findings.by_kind == {}
    second = lp.plan_repair(after, expected(), "xn", next_after, lock_fields=True)
    assert second.is_empty(), second.counts()
    # The new row took its id, so the counter of the table follows it.
    assert next_after == next_id + 1
    for item in after.items.values():
        assert item.hash == lp.item_hash(item.guid)
        assert lp.parse_locks(item.user_fields) == lp.wanted_locks(item.item_type, True)


def test_a_row_that_holds_an_empty_list_of_locks_is_rewritten_with_an_empty_text(faulty_library, tmp_path):
    snapshot, next_id = read(faulty_library)
    plan = lp.plan_repair(snapshot, expected(), "xn", next_id, lock_fields=False)
    lp.write_plan_database(plan, tmp_path / "plan.db", 2000)
    apply(faulty_library, tmp_path / "plan.db", columns_of(faulty_library))
    # Plex's API leaves "lockedFields=" when it unlocks every field. It means no lock, but it is not the empty text.
    connection = sqlite3.connect(faulty_library)
    connection.execute("UPDATE metadata_items SET user_fields = 'lockedFields=' WHERE id = 4")
    connection.commit()
    connection.close()

    after, next_after = read(faulty_library)
    second = lp.plan_repair(after, expected(), "xn", next_after, lock_fields=False)
    assert second.value_changes == {4: ["user_fields"]}
    lp.write_plan_database(second, tmp_path / "plan2.db", 2000)
    apply(faulty_library, tmp_path / "plan2.db", columns_of(faulty_library))
    connection = sqlite3.connect(faulty_library)
    try:
        assert connection.execute("SELECT COUNT(*) FROM metadata_items WHERE user_fields <> ''").fetchone() == (0,)
    finally:
        connection.close()


def test_the_repair_clears_the_values_and_tags_that_must_be_empty_and_deletes_the_play_state(faulty_library, tmp_path):
    snapshot, next_id = read(faulty_library)
    plan = lp.plan_repair(snapshot, expected(), "xn", next_id, lock_fields=False)
    lp.write_plan_database(plan, tmp_path / "plan.db", 2000)
    blobs = build_blobs(tmp_path / "blobs.db", [3, 4, 5, 8, 77])
    apply(faulty_library, tmp_path / "plan.db", columns_of(faulty_library))
    apply(blobs, None, None, plex_sql.blob_statements(str(faulty_library)))

    assert plex_sql.check_no_leftovers(faulty_library, blobs, [10]) == []
    connection = sqlite3.connect(faulty_library)
    try:
        assert connection.execute("SELECT summary FROM metadata_items WHERE id = 1").fetchone() == ("",)
        assert connection.execute("SELECT COUNT(*) FROM taggings WHERE tag_id = 2").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM metadata_item_views WHERE library_section_id = 10").fetchone() == (0,)
        # The other section keeps its view and its setting.
        assert connection.execute("SELECT COUNT(*) FROM metadata_item_views").fetchone() == (1,)
        assert connection.execute("SELECT COUNT(*) FROM metadata_item_settings").fetchone() == (1,)
        # With --locks off no lock is left.
        assert connection.execute("SELECT COUNT(*) FROM metadata_items WHERE user_fields <> ''").fetchone() == (0,)
        # A genre that differs only in case from an existing tag gets its own tag (tags.tag compares without case).
        assert connection.execute("SELECT COUNT(*) FROM tags WHERE tag_type = 1 AND tag = 'Rock' COLLATE BINARY").fetchone() == (1,)
        # A new row holds an empty text, never NULL, in its text columns (the search index of Plex fails on NULL).
        new_row = connection.execute(
            "SELECT original_title, summary, studio FROM metadata_items WHERE id = ?", (next_id,)
        ).fetchone()
        assert new_row == ("", "", "")
    finally:
        connection.close()
    connection = sqlite3.connect(blobs)
    try:
        assert connection.execute("SELECT linked_id FROM blobs ORDER BY linked_id").fetchall() == [(3,), (4,), (5,), (8,)]
    finally:
        connection.close()


def test_a_new_row_without_a_template_row_stops_the_transaction_and_changes_nothing(tmp_path):
    def rows(connection):
        # The section holds a track but no album row and no artist row, so a new row has no row to copy.
        plex_row(connection, 3, 10, TRACK_TYPE, 2, "a", index=1)
        add_track_file(connection, 3, 10, F1980 + "/01 - a.flac")

    library = build_plex_library(tmp_path / "library.db", rows)
    snapshot, next_id = read(library)
    plan = lp.plan_repair(snapshot, lc.build_expected("lossless", [CATALOG[0]]), "xn", next_id, lock_fields=True)
    assert len(plan.new_ids) == 2
    lp.write_plan_database(plan, tmp_path / "plan.db", 2000)
    with pytest.raises(sqlite3.Error):
        apply(library, tmp_path / "plan.db", columns_of(library))
    after, _ = read(library)
    assert after.items[3].title == "a" and len(after.items) == 1


def test_a_file_that_plex_holds_twice_keeps_the_row_with_the_lowest_id(tmp_path):
    def rows(connection):
        faulty_rows(connection)
        plex_row(connection, 20, 10, TRACK_TYPE, 2, "a", index=1)
        add_track_file(connection, 20, 10, F1980 + "/01 - a.flac")

    library = build_plex_library(tmp_path / "library.db", rows)
    snapshot, next_id = read(library)
    plan = lp.plan_repair(snapshot, expected(), "xn", next_id, lock_fields=True)
    assert 20 in plan.deletes and 3 in plan.rows
    assert plan.findings.by_kind["duplicate_track"].count == 1


def test_a_plex_track_that_the_catalog_lacks_keeps_its_row_and_its_album_and_artist(tmp_path):
    def rows(connection):
        faulty_rows(connection)
        plex_row(connection, 30, 10, ARTIST_TYPE, None, "Gone")
        plex_row(connection, 31, 10, ALBUM_TYPE, 30, "Old")
        plex_row(connection, 32, 10, TRACK_TYPE, 31, "old", index=1)
        add_track_file(connection, 32, 10, "Rock/Rock/Gone/[1970] Old/01 - old.flac")

    library = build_plex_library(tmp_path / "library.db", rows)
    snapshot, next_id = read(library)
    plan = lp.plan_repair(snapshot, expected(), "xn", next_id, lock_fields=True)
    assert {30, 31} <= plan.kept_rows
    assert not {30, 31, 32} & set(plan.deletes)
    assert 32 not in plan.rows
    assert plan.findings.by_kind["missing_track"].examples[0][1] == "in Plex"
