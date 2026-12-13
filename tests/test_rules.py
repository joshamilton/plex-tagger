################################################################################
### test_rules.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of the rule registry and of the duplicate-artists rule: finding the
### groups in a fake library database, the report, the merge through a local
### HTTP stub, and a whole run on the fake scratch server. The token is fake.
################################################################################

import argparse
import csv
import sqlite3

import pytest

from plex_api import PlexClient, PlexServerError
from plex_changes import RunContext
from rules import RULES, duplicate_artists

from conftest import FAKE_TOKEN
from test_plex_changes import make_arguments

ARTIST, ALBUM, TRACK = 8, 9, 10

# (id, section, parent, type, title). Lossless is section 10, lossy is section 8, and
# section 3 is not a music library.
MUSIC_ROWS = [
    # Lossless: "Alpha" has two rows. Album 11 under row 1 and album 12 under row 2 have the same title.
    (1, 10, None, ARTIST, "Alpha"),
    (2, 10, None, ARTIST, "Alpha"),
    (11, 10, 1, ALBUM, "Shared"),
    (12, 10, 2, ALBUM, "Shared"),
    (13, 10, 2, ALBUM, "Other"),
    (31, 10, 11, TRACK, "T1"),
    (32, 10, 11, TRACK, "T2"),
    (33, 10, 12, TRACK, "T3"),
    # Lossless: "Beta" has three rows and no children.
    (5, 10, None, ARTIST, "Beta"),
    (6, 10, None, ARTIST, "Beta"),
    (7, 10, None, ARTIST, "Beta"),
    # Lossless: a lone artist, and a title that differs from "Alpha" only by case.
    (9, 10, None, ARTIST, "Gamma"),
    (10, 10, None, ARTIST, "alpha"),
    # Lossy: the same title as a lossless group is a group of its own.
    (20, 8, None, ARTIST, "Alpha"),
    (21, 8, None, ARTIST, "Alpha"),
    # Not a music library: never touched.
    (40, 3, None, ARTIST, "Alpha"),
    (41, 3, None, ARTIST, "Alpha"),
]


def add_music_rows(tree, rows=MUSIC_ROWS) -> None:
    """Put rows into the metadata_items table of the fake source database."""
    connection = sqlite3.connect(tree["source"] / "com.plexapp.plugins.library.db")
    connection.executemany(
        "INSERT INTO metadata_items (id, library_section_id, parent_id, metadata_type, title) VALUES (?, ?, ?, ?, ?)",
        rows,
    )
    connection.commit()
    connection.close()


def read_report(tree) -> list[dict]:
    with (tree["output"] / "plex_tagger_changes.csv").open(newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.fixture
def music_context(source_tree):
    """A run context on the fake database with the music rows. It has no client."""
    add_music_rows(source_tree)
    context = RunContext.from_arguments(make_arguments(source_tree))
    yield context
    context.close()


def stub_artists(server) -> None:
    """Put the artists of the music rows that are in a group on the stub, with the right sections."""
    for row_id, section, _, row_type, title in MUSIC_ROWS:
        if row_type == ARTIST and section in (8, 10):
            server.artists[row_id] = (title, section)

################################################################################
### Registry
################################################################################

def test_every_rule_has_the_names_a_rule_needs():
    assert RULES
    for module in RULES:
        assert isinstance(module.NAME, str) and module.NAME
        assert isinstance(module.HELP, str) and module.HELP
        assert module.METHOD in ("api", "sql")
        for function in ("add_arguments", "find_changes", "apply_change"):
            assert callable(getattr(module, function))


def test_the_registry_holds_the_duplicate_artists_rule_first():
    assert RULES[0] is duplicate_artists
    assert duplicate_artists.NAME == "duplicate-artists"
    assert duplicate_artists.METHOD == "api"


def test_the_rule_adds_no_options():
    parser = argparse.ArgumentParser()
    duplicate_artists.add_arguments(parser)
    assert vars(parser.parse_args([])) == {}

################################################################################
### Finding the groups
################################################################################

def test_a_library_without_artists_has_no_change(source_tree):
    context = RunContext.from_arguments(make_arguments(source_tree))
    try:
        assert duplicate_artists.find_changes(context) == []
    finally:
        context.close()


def test_the_groups_are_found_in_each_library_and_section(music_context):
    changes = duplicate_artists.find_changes(music_context)
    assert [(c.library, c.where, c.item_id, c.count) for c in changes] == [
        ("lossless", "Alpha", "1", 2),
        ("lossless", "Beta", "5", 3),
        ("lossy", "Alpha", "20", 2),
    ]


def test_the_row_with_the_lowest_id_stays_and_the_change_describes_the_rows(music_context):
    alpha, beta, lossy = duplicate_artists.find_changes(music_context)
    assert alpha.rule == "duplicate-artists"
    assert (alpha.item_type, alpha.field, alpha.method, alpha.status) == ("artist", "merge", "api", "planned")
    assert alpha.new_value == "1"
    assert alpha.old_value == "1 (1 albums, 2 tracks); 2 (2 albums, 1 tracks)"
    assert beta.old_value == "5 (0 albums, 0 tracks); 6 (0 albums, 0 tracks); 7 (0 albums, 0 tracks)"
    assert lossy.old_value == "20 (0 albums, 0 tracks); 21 (0 albums, 0 tracks)"


def test_the_change_notes_album_titles_that_occur_under_more_than_one_row(music_context):
    alpha, beta, lossy = duplicate_artists.find_changes(music_context)
    assert alpha.message == "1 album title(s) occur under more than one row"
    assert beta.message == "" and lossy.message == ""


def test_a_lone_artist_a_title_that_differs_by_case_and_other_sections_are_not_groups(music_context):
    titles = {(c.library, c.where) for c in duplicate_artists.find_changes(music_context)}
    assert ("lossless", "Gamma") not in titles
    assert ("lossless", "alpha") not in titles
    assert sum(1 for c in duplicate_artists.find_changes(music_context) if c.where == "Alpha") == 2


def test_the_library_option_limits_the_groups(source_tree):
    add_music_rows(source_tree)
    context = RunContext.from_arguments(make_arguments(source_tree, library="lossy"))
    try:
        assert [c.library for c in duplicate_artists.find_changes(context)] == ["lossy"]
    finally:
        context.close()


def test_a_second_run_after_the_merge_finds_nothing(source_tree):
    add_music_rows(source_tree)
    connection = sqlite3.connect(source_tree["source"] / "com.plexapp.plugins.library.db")
    connection.execute("DELETE FROM metadata_items WHERE id IN (2, 6, 7, 21)")
    connection.commit()
    connection.close()
    context = RunContext.from_arguments(make_arguments(source_tree))
    try:
        assert duplicate_artists.find_changes(context) == []
    finally:
        context.close()


def test_a_dry_run_writes_the_groups_to_the_report_and_sends_nothing(run_main, base_arguments, source_tree, fake_server):
    add_music_rows(source_tree)
    assert run_main(base_arguments + ["--dry-run"]) == 0
    rows = read_report(source_tree)
    assert [(r["library"], r["where"], r["item_id"], r["status"]) for r in rows] == [
        ("lossless", "Alpha", "1", "planned"),
        ("lossless", "Beta", "5", "planned"),
        ("lossy", "Alpha", "20", "planned"),
    ]
    assert rows[0]["message"] == "1 album title(s) occur under more than one row"
    assert fake_server.requests == []

################################################################################
### Applying a change
################################################################################

def apply_first_change(music_context, fake_server, index=0):
    music_context.client = PlexClient(fake_server.url, FAKE_TOKEN)
    changes = duplicate_artists.find_changes(music_context)
    duplicate_artists.apply_change(changes[index], music_context)
    return changes[index]


def merge_requests(server) -> list[str]:
    return [path for method, path, _ in server.requests if method == "PUT"]


def test_a_group_is_merged_into_the_lowest_id(music_context, fake_server):
    stub_artists(fake_server)
    apply_first_change(music_context, fake_server)
    assert merge_requests(fake_server) == ["/library/metadata/1/merge?ids=2"]
    assert 2 not in fake_server.artists and 1 in fake_server.artists


def test_a_group_of_three_is_one_call_with_two_ids(music_context, fake_server):
    stub_artists(fake_server)
    apply_first_change(music_context, fake_server, index=1)
    assert merge_requests(fake_server) == ["/library/metadata/5/merge?ids=6,7"]


def test_the_token_is_only_in_the_header(music_context, fake_server):
    stub_artists(fake_server)
    apply_first_change(music_context, fake_server)
    for _, path, headers in fake_server.requests:
        assert FAKE_TOKEN not in path
        assert headers["X-Plex-Token"] == FAKE_TOKEN


def test_a_row_with_another_title_on_the_server_stops_before_the_merge(music_context, fake_server):
    stub_artists(fake_server)
    fake_server.artists[2] = ("Not Alpha", 10)
    with pytest.raises(PlexServerError, match="not the artist 'Alpha'"):
        apply_first_change(music_context, fake_server)
    assert merge_requests(fake_server) == []


def test_a_row_in_another_section_on_the_server_stops_before_the_merge(music_context, fake_server):
    stub_artists(fake_server)
    fake_server.artists[2] = ("Alpha", 8)
    with pytest.raises(PlexServerError):
        apply_first_change(music_context, fake_server)
    assert merge_requests(fake_server) == []


def test_a_row_that_the_server_does_not_have_stops_before_the_merge(music_context, fake_server):
    stub_artists(fake_server)
    del fake_server.artists[2]
    with pytest.raises(PlexServerError, match="not on the scratch server"):
        apply_first_change(music_context, fake_server)
    assert merge_requests(fake_server) == []


def test_a_merged_row_that_is_still_there_fails_the_change(music_context, fake_server):
    stub_artists(fake_server)
    fake_server.merge_removes = False
    with pytest.raises(PlexServerError, match="still there"):
        apply_first_change(music_context, fake_server)


def test_a_survivor_that_is_gone_fails_the_change(music_context, fake_server):
    stub_artists(fake_server)
    music_context.client = PlexClient(fake_server.url, FAKE_TOKEN)
    change = duplicate_artists.find_changes(music_context)[0]

    def remove_both_on_merge(*args, **kwargs):
        fake_server.artists.clear()

    music_context.client.merge_items = remove_both_on_merge
    with pytest.raises(PlexServerError, match="is gone"):
        duplicate_artists.apply_change(change, music_context)


def test_a_server_error_on_the_merge_fails_the_change_without_the_token(music_context, fake_server):
    stub_artists(fake_server)
    fake_server.merge_status = 500
    with pytest.raises(PlexServerError) as error:
        apply_first_change(music_context, fake_server)
    assert FAKE_TOKEN not in str(error.value)


def test_a_group_that_changed_in_the_database_is_not_merged(music_context, fake_server):
    stub_artists(fake_server)
    music_context.client = PlexClient(fake_server.url, FAKE_TOKEN)
    change = duplicate_artists.find_changes(music_context)[0]
    change.count = 3
    with pytest.raises(ValueError, match="not the rows of the change"):
        duplicate_artists.apply_change(change, music_context)
    assert fake_server.requests == []


def test_a_survivor_that_is_not_in_the_database_is_not_merged(music_context, fake_server):
    music_context.client = PlexClient(fake_server.url, FAKE_TOKEN)
    change = duplicate_artists.find_changes(music_context)[0]
    change.item_id = "999"
    with pytest.raises(ValueError, match="not in the database"):
        duplicate_artists.apply_change(change, music_context)
    assert fake_server.requests == []

################################################################################
### A whole run on the fake scratch server
################################################################################

def test_a_run_that_applies_changes_merges_every_group_and_writes_the_finished_databases(
    run_main, base_arguments, source_tree, scratch_setup
):
    add_music_rows(source_tree)
    stub_artists(scratch_setup.server)
    assert run_main(base_arguments + scratch_setup.arguments) == 0
    assert merge_requests(scratch_setup.server) == [
        "/library/metadata/1/merge?ids=2",
        "/library/metadata/5/merge?ids=6,7",
        "/library/metadata/20/merge?ids=21",
    ]
    rows = read_report(source_tree)
    assert [row["status"] for row in rows] == ["applied"] * 3
    assert (source_tree["output"] / "finished" / "com.plexapp.plugins.library.db").exists()
    assert scratch_setup.docker.verbs() == ["stop", "start", "context", "port", "stop"]


def test_a_failed_merge_stops_the_run_and_writes_no_finished_databases(
    run_main, base_arguments, source_tree, scratch_setup
):
    add_music_rows(source_tree)
    stub_artists(scratch_setup.server)
    scratch_setup.server.merge_status = 500
    assert run_main(base_arguments + scratch_setup.arguments) == 1
    assert [row["status"] for row in read_report(source_tree)] == ["failed", "planned", "planned"]
    assert FAKE_TOKEN not in source_tree["log"].read_text()
    assert not (source_tree["output"] / "finished").exists()
    assert scratch_setup.docker.verbs()[-1] == "stop"
