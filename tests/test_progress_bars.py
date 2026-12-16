################################################################################
### test_progress_bars.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of the numbered progress bars: the helper (src/plex_tagger_helper.py),
### the count of the steps of a run (count_steps), the ticks of each function that
### has a progress argument, and that each part of a run shows as many steps as the
### count says. Bars are drawn only when a test forces them on. No test uses a
### Plex server.
################################################################################

import io
import logging
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import library_compare as lc
import plex_data
import plex_sql
import plex_tagger_helper as helper
import rebuild_library as rl
from plex_api import PlexClient, PlexServerError
from plex_tagger_helper import (
    check_database,
    check_step_count,
    complete_bar,
    copy_and_check,
    copy_file,
    next_step,
    progress_bar,
    start_steps,
    step_note,
    step_or_note,
    steps_shown,
)

from conftest import FAKE_TOKEN, build_database
from test_library_compare import RecordingClient, expected_of, plan_for, right_snapshot, scanned_snapshot
from test_plex_sql import MUSIC, delete_databases, expected_after, mixed_database
from test_rebuild_library import (
    FakeClient,
    TEST_SET,
    FakeScratch,
    make_context,
    make_target,
    right_snapshot as right_rebuild_snapshot,
    snapshot_with_a_misnamed_artist_row,
    sql_sources,
    waits_that_record,
)
from test_scratch_server import DATABASE_NAMES, make_server, make_working_copies


class Terminal(io.StringIO):
    """A stand-in for the standard error that says it is a terminal."""

    def isatty(self) -> bool:
        return True


def make_terminal(monkeypatch) -> Terminal:
    """Make the standard error a terminal, so that bars are drawn and count their ticks.

    A test calls this itself: a fixture would be undone when pytest starts to capture the output of the test.
    """
    stream = Terminal()
    monkeypatch.setattr(sys, "stderr", stream)
    return stream


def ticks_of(function, *arguments, **keywords):
    """Call a function with a progress argument, and give its result and the sum of the ticks."""
    ticks = []
    result = function(*arguments, progress=ticks.append, **keywords)
    return result, sum(ticks)

################################################################################
### progress_bar
################################################################################

def test_a_bar_shows_the_step_the_description_the_percentage_the_count_and_the_rate(capsys):
    bar = progress_bar("Step 3 of 30", "Checking x.db", 5, "table", disable=False)
    bar.update(5)
    bar.close()
    shown = capsys.readouterr().err
    assert "Step 3 of 30" in shown and "Checking x.db" in shown
    assert "100%|" + "█" * 20 + "|" in shown
    assert "5/5 tables [" in shown and "table/s]" in shown


def test_a_bar_of_bytes_scales_the_count(capsys):
    bar = progress_bar("Step 1 of 2", "Copying x.db", 2048, "B", disable=False)
    bar.update(2048)
    bar.close()
    shown = capsys.readouterr().err
    assert "2.00k/2.00k" in shown and "B/s]" in shown and "tables" not in shown


def test_a_bar_without_a_total_shows_the_time_used_and_no_percentage(capsys):
    bar = progress_bar("Step 7 of 30", "Stopping the test server", disable=False)
    bar.update(0)
    bar.close()
    shown = capsys.readouterr().err
    assert "Stopping the test server" in shown and "00:00" in shown and "%" not in shown


def test_bars_are_off_when_the_output_is_not_a_terminal(capsys):
    bar = progress_bar("Step 1 of 2", "Copying x.db", 10, "B")
    bar.update(10)
    bar.close()
    assert bar.disable is True
    assert capsys.readouterr().err == ""


def test_bars_are_on_when_the_output_is_a_terminal(monkeypatch):
    terminal = make_terminal(monkeypatch)
    bar = progress_bar("Step 1 of 2", "Copying x.db", 10, "B")
    bar.update(10)
    enabled = not bar.disable  # close() turns a bar off
    bar.close()
    assert enabled and "Copying x.db" in terminal.getvalue()


def test_a_bar_stays_on_the_screen_when_it_ends():
    assert progress_bar("Step 1 of 2", "x", 3, "item").leave is True


def test_the_label_and_the_description_are_padded_to_fixed_widths():
    assert helper.format_description("", "Copying").startswith("Copying")
    assert helper.format_description("", "x" * 80).endswith("x ")
    start_steps(30)
    text = helper.format_description("Step 2 of 30", "Copying")
    assert text.startswith("Step 2 of 30" + "  ")
    assert text.index("Copying") == len("Step 30 of 30") + 2
    assert len(text) == len("Step 30 of 30") + 2 + helper.DESCRIPTION_WIDTH

################################################################################
### The numbers of the steps
################################################################################

def test_steps_are_numbered_from_one_to_n_and_each_start_is_in_the_log(caplog):
    caplog.set_level(logging.INFO)
    start_steps(3)
    assert [next_step("a"), next_step("b"), next_step("c")] == ["Step 1 of 3", "Step 2 of 3", "Step 3 of 3"]
    assert steps_shown() == 3
    assert [record.getMessage() for record in caplog.records] == ["Step 1 of 3: a", "Step 2 of 3: b", "Step 3 of 3: c"]


def test_nothing_is_numbered_before_a_run_starts(caplog):
    caplog.set_level(logging.INFO)
    assert next_step("a") == "" and steps_shown() == 0
    assert caplog.records == []


def test_starting_again_resets_the_count():
    start_steps(2)
    next_step("a")
    start_steps(5)
    assert steps_shown() == 0 and next_step("b") == "Step 1 of 5"


def test_the_check_is_silent_when_the_steps_shown_equal_n(caplog):
    start_steps(2)
    next_step("a")
    next_step("b")
    assert check_step_count() is True
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_the_check_writes_a_warning_when_the_steps_shown_differ_from_n(caplog):
    start_steps(3)
    next_step("a")
    assert check_step_count() is False
    assert "showed 1 step(s), and 3 were expected" in caplog.text


def test_the_check_has_nothing_to_compare_when_no_run_started():
    assert check_step_count() is True


def test_a_note_is_one_step_with_a_log_line_and_a_line_on_a_terminal_only(caplog, monkeypatch, capsys):
    caplog.set_level(logging.INFO)
    start_steps(2)
    step_note("Merging album rows", "none to merge")
    assert steps_shown() == 1 and "Step 1 of 2: Merging album rows" in caplog.text and "none to merge" in caplog.text
    assert capsys.readouterr().err == ""
    terminal = make_terminal(monkeypatch)
    step_note("Merging album rows", "none to merge")
    assert terminal.getvalue().startswith("Step 2 of 2") and terminal.getvalue().rstrip().endswith("none to merge")


def test_a_step_with_work_is_a_bar_that_ends_at_its_total(monkeypatch):
    terminal = make_terminal(monkeypatch)
    start_steps(1)
    with step_or_note("Reading", 10, "item", "nothing") as bar:
        bar.update(4)
    assert steps_shown() == 1 and bar.n == bar.total == 10


def test_a_step_without_work_is_a_note_and_has_no_bar():
    start_steps(1)
    with step_or_note("Reading", 0, "item", "nothing") as bar:
        assert bar is None
    assert steps_shown() == 1


def test_a_step_that_stops_with_an_error_is_not_completed(monkeypatch):
    terminal = make_terminal(monkeypatch)
    start_steps(1)
    with pytest.raises(RuntimeError):
        with step_or_note("Reading", 10, "item", "nothing") as bar:
            bar.update(4)
            raise RuntimeError("stop")
    assert bar.n == 4


def test_a_bar_without_a_total_is_not_changed_when_it_is_completed():
    bar = progress_bar("", "x")
    complete_bar(bar)
    assert bar.total is None and bar.n == 0

################################################################################
### Copy and check
################################################################################

def test_a_copy_is_one_step_with_a_bar_of_its_bytes(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"abc" * 1000)
    start_steps(3)
    copy_file(source, tmp_path / "copy.bin")
    assert steps_shown() == 1


def test_a_copy_that_gets_a_progress_function_makes_no_step_and_ticks_its_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(helper, "CHUNK_BYTES", 1000)
    source = tmp_path / "source.bin"
    source.write_bytes(b"abc" * 1000)
    start_steps(3)
    _, ticks = ticks_of(copy_file, source, tmp_path / "copy.bin")
    assert steps_shown() == 0 and ticks == 3000


def test_a_copy_bar_has_the_description_that_is_given(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    source = tmp_path / "source.bin"
    source.write_bytes(b"abc")
    start_steps(3)
    copy_file(source, tmp_path / "a.bin", description="Loading a.bin")
    copy_file(source, tmp_path / "b.bin")
    assert "Step 1 of 3: Loading a.bin" in caplog.text and "Step 2 of 3: Copying source.bin" in caplog.text


def test_a_check_is_one_step_with_one_tick_for_each_table(tmp_path, monkeypatch):
    make_terminal(monkeypatch)
    made = []
    real = helper.step_bar

    def recording(description, total=None, unit="item"):
        bar = real(description, total, unit)
        made.append(bar)
        return bar

    monkeypatch.setattr(helper, "step_bar", recording)
    path = build_database(tmp_path / "ok.db", ["CREATE TABLE a (x)", "CREATE TABLE b (x)", "CREATE TABLE c (x)"])
    start_steps(1)
    assert check_database(path) is True
    assert steps_shown() == 1 and len(made) == 1
    assert made[0].total == 3 and made[0].n == 3  # the bar counted the three ticks (it is closed now)


def test_a_copy_and_check_is_two_steps(tmp_path):
    source = build_database(tmp_path / "src.db", ["CREATE TABLE a (x)"])
    start_steps(2)
    copy_and_check(source, tmp_path / "work" / "copy.db", check_database)
    assert steps_shown() == 2

################################################################################
### The ticks of each function that has a progress argument
################################################################################

def test_the_answers_of_a_type_tick_the_ids_of_each_batch_also_when_a_batch_is_gone(fake_server, monkeypatch):
    import plex_api
    monkeypatch.setattr(plex_api, "READ_BATCH_SIZE", 2)
    client = PlexClient(fake_server.url, FAKE_TOKEN)

    def get_container(path, params=None, timeout=30):
        if path.endswith("/3,4"):
            raise PlexServerError("gone", 404)
        if path.startswith("/library/sections"):
            return {"totalSize": 5, "Metadata": [{"ratingKey": str(number)} for number in range(1, 6)]}
        return {"Metadata": [{"ratingKey": part} for part in path.rsplit("/", 1)[1].split(",")]}

    client.get_container = get_container
    ticks = []
    items = list(client.iter_item_answers(10, 10, progress=ticks.append))
    assert len(items) == 3 and sum(ticks) == 5


def test_the_read_of_a_library_ticks_every_item_that_the_lists_found(monkeypatch):
    class Client:
        def iter_item_answers(self, section, item_type, progress=None):
            for number in range(item_type):
                yield {"ratingKey": str(item_type * 100 + number)}
            progress(item_type)

    monkeypatch.setattr(lc, "read_item_from_answer", lambda item, item_type, library: SimpleNamespace(
        row_id=int(item["ratingKey"]), locked=set(), item_type=item_type))
    snapshot, ticks = ticks_of(lc.read_snapshot_from_server, Client(), 10, "lossless")
    assert len(snapshot.items) == ticks == lc.ARTIST_TYPE + lc.ALBUM_TYPE + lc.TRACK_TYPE


def test_the_fill_ticks_one_for_each_call():
    plan = plan_for(scanned_snapshot())
    client = RecordingClient()
    sent, ticks = ticks_of(lc.apply_fill, client, 10, plan)
    assert sent == ticks == plan.call_count() == len(client.calls) and sent > 0


def test_the_fill_ticks_one_for_each_call_of_the_disc_the_track_number_and_the_title():
    snapshot = right_snapshot()
    for number, row in enumerate(snapshot.of_type(lc.TRACK_TYPE)):
        row.disc, row.index, row.title = 7, number + 50, f"wrong {number}"
    plan = plan_for(snapshot)
    client = RecordingClient()
    sent, ticks = ticks_of(lc.apply_fill, client, 10, plan)
    assert plan.discs and plan.track_numbers and plan.track_titles
    assert sent == ticks == plan.call_count() == len(client.calls)


def test_the_fill_without_a_progress_function_sends_the_same_calls():
    plan = plan_for(scanned_snapshot())
    client = RecordingClient()
    assert lc.apply_fill(client, 10, plan) == plan.call_count()


def test_the_comparison_ticks_one_for_each_of_its_parts():
    findings = lc.Findings()
    _, ticks = ticks_of(lc.compare_library, right_snapshot(), expected_of(), findings)
    assert ticks == lc.COMPARE_CHECKS


def test_the_separation_ticks_one_for_each_folder_that_moves(tmp_path):
    path = mixed_database(tmp_path)
    connection = plex_sql.open_writable_database(path)
    separations = plex_sql.plan_separations(connection, 10, "lossless")
    _, ticks = ticks_of(plex_sql.separate_albums, connection, separations)
    connection.close()
    assert len(separations) > 0 and ticks == len(separations)


def test_the_delete_ticks_one_for_each_statement_and_the_checks_one_for_each_part(tmp_path):
    library, _ = delete_databases(tmp_path)
    connection = plex_sql.open_writable_database(library)
    before = plex_sql.measure(connection, MUSIC)
    deleted, delete_ticks = ticks_of(plex_sql.delete_rows, connection, MUSIC)
    problems, check_ticks = ticks_of(plex_sql.check_deletions, connection, MUSIC, before, deleted)
    connection.close()
    assert delete_ticks == plex_sql.DELETE_STATEMENTS and check_ticks == plex_sql.DELETION_CHECKS and problems == []


def test_the_delete_without_a_row_to_delete_still_ticks_every_statement(tmp_path):
    library, _ = delete_databases(tmp_path)
    connection = plex_sql.open_writable_database(library)
    plex_sql.delete_rows(connection, MUSIC)
    _, ticks = ticks_of(plex_sql.delete_rows, connection, MUSIC)
    connection.close()
    assert ticks == plex_sql.DELETE_STATEMENTS


def test_the_blob_delete_ticks_one_for_each_row_in_batches(tmp_path, monkeypatch):
    monkeypatch.setattr(plex_sql, "BLOB_BATCH", 2)
    library, blobs = delete_databases(tmp_path)
    connection = plex_sql.open_writable_database(library)
    plex_sql.delete_rows(connection, MUSIC)
    connection.close()
    ticks = []
    deleted, problems = plex_sql.edit_blobs(blobs, library, progress=ticks.append)
    assert (deleted, problems) == (3, []) and ticks == [2, 1]
    assert plex_sql.count_orphan_blobs_in_copies(blobs, library, edited=True) == 0


def test_the_count_of_blobs_before_the_edit_is_the_number_that_the_edit_deletes(tmp_path):
    library, blobs = delete_databases(tmp_path)
    connection = plex_sql.open_writable_database(library)
    plex_sql.delete_rows(connection, MUSIC)
    connection.close()
    counted = plex_sql.count_orphan_blobs_in_copies(blobs, library, edited=True)
    _, ticks = ticks_of(plex_sql.edit_blobs, blobs, library)
    assert counted == 3 and ticks == 3


def test_the_check_for_leftovers_ticks_one_for_each_database(tmp_path):
    library, blobs = delete_databases(tmp_path)
    problems, ticks = ticks_of(plex_sql.check_no_leftovers, library, blobs, MUSIC)
    assert len(problems) == 8 and ticks == plex_sql.LEFTOVER_CHECKS


def test_the_merge_ticks_one_for_each_group(tmp_path):
    snapshot = lc.Snapshot(10)
    rows = []
    for row_id, parent, title in ((1, 7, "Hits"), (2, 7, "Hits"), (3, 8, "Other"), (4, 8, "Other"), (5, 8, "Other"), (6, 9, "Single")):
        item = SimpleNamespace(row_id=row_id, parent_id=parent, title=title, item_type=rl.ALBUM_TYPE)
        snapshot.items[row_id] = item
    matched = SimpleNamespace(folders_of_row={row_id: {"folder %d" % ((row_id > 2) + (row_id > 5))} for row_id in range(1, 7)})
    context = make_context(tmp_path)
    context.client = FakeClient()
    groups = rl.find_plain_duplicate_groups(snapshot, matched)
    merged, ticks = ticks_of(rl.merge_plain_duplicates, context, snapshot, matched)
    assert len(groups) == 2 and ticks == 2 and merged == 3

def test_the_rename_step_ticks_one_for_each_rename_and_each_batch_of_artist_merges(tmp_path):
    snapshot, _, _, _ = snapshot_with_a_misnamed_artist_row()
    album = next(item for item in snapshot.of_type(rl.ALBUM_TYPE) if item.title == "Comp")
    album.title = "Wrong"
    matched = lc.match_tracks(snapshot, make_target().expected)
    plan = lc.plan_renames(snapshot, matched)
    total = rl.count_rename_calls(snapshot, matched, plan)
    context = make_context(tmp_path)
    context.client = FakeClient()
    merged, ticks = ticks_of(rl.rename_rows, context, snapshot, matched, plan)
    assert (merged, total) == (1, 3) and ticks == total


def test_the_artist_merge_of_many_rows_ticks_one_for_each_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(rl, "MERGE_BATCH", 2)
    snapshot = lc.Snapshot(10)
    for row_id in range(1, 6):
        snapshot.items[row_id] = lc.PlexItem(row_id, rl.ARTIST_TYPE, 0, "Same", "Same")
    matched = SimpleNamespace(skipped_ids=set())
    plan = lc.RenamePlan()
    context = make_context(tmp_path)
    context.client = FakeClient()
    total = rl.count_rename_calls(snapshot, matched, plan)  # before the call, as the run counts it
    merged, ticks = ticks_of(rl.rename_rows, context, snapshot, matched, plan)
    assert merged == 4 and ticks == total == 2


################################################################################
### The waits
################################################################################

def test_a_wait_ticks_with_zero_at_each_poll(server_folder, fake_server):
    server, _, _ = make_server(server_folder, fake_server)
    answers = iter([False, False, False, True])
    ticks = []
    server.wait_until(lambda: next(answers), 60, "x", progress=ticks.append)
    assert ticks == [0, 0, 0]


def test_the_bar_of_the_empty_step_counts_the_tracks_that_are_gone(monkeypatch):
    ticker = SimpleNamespace(now=0.0)
    monkeypatch.setattr(rl, "clock", lambda: ticker.now)
    monkeypatch.setattr(rl, "sleep", lambda seconds: setattr(ticker, "now", ticker.now + seconds))
    counts = iter([(1, 1, 8), (1, 1, 3), (0, 0, 0)])
    monkeypatch.setattr(rl, "read_counts", lambda client, section: next(counts, (0, 0, 0)))
    seen = []

    class Bar:
        total, n = 10, 0

        def refresh(self):
            seen.append(self.n)

    rl.wait_for_empty(None, 10, "x", bar=Bar())
    assert seen[:3] == [2, 7, 10] and seen[-1] == 10

################################################################################
### The count of the steps of a run
################################################################################

def arguments_of(dry_run=False, test_set=None, keep_test_library=False):
    return SimpleNamespace(dry_run=dry_run, test_set=test_set, keep_test_library=keep_test_library)


def test_the_count_for_each_kind_of_run():
    assert rl.count_steps(arguments_of(dry_run=True)) == 6
    assert rl.count_steps(arguments_of(dry_run=True, test_set=Path("set.yml"))) == 6
    assert rl.count_steps(arguments_of(test_set=Path("set.yml"))) == 32
    assert rl.count_steps(arguments_of(test_set=Path("set.yml"), keep_test_library=True)) == 39
    assert rl.count_steps(arguments_of()) == 40


def test_a_real_run_adds_the_steps_of_the_finished_databases_and_of_the_empty_step():
    assert rl.count_steps(arguments_of()) - rl.count_steps(arguments_of(test_set=Path("set.yml"))) == (
        rl.FINISHED_STEPS + rl.EMPTY_AND_SCAN_STEPS - rl.SCAN_TEST_LIBRARY_STEPS
    )


def test_a_test_set_writes_and_checks_the_finished_databases_only_with_keep_test_library():
    plain = rl.count_steps(arguments_of(test_set=Path("set.yml")))
    kept = rl.count_steps(arguments_of(test_set=Path("set.yml"), keep_test_library=True))
    assert kept - plain == rl.FINISHED_STEPS


################################################################################
### Each part of a run shows as many steps as the count says
################################################################################

def test_the_copies_of_the_databases_show_the_steps_of_the_count(source_tree):
    sources = {
        "library": source_tree["source"] / "com.plexapp.plugins.library.db",
        "blobs": source_tree["source"] / "com.plexapp.plugins.library.blobs.db",
        "catalog": source_tree["dir"] / "catalog.db",
    }
    start_steps(100)
    plex_data.prepare_copies(sources, source_tree["data"], source_tree["catalog"])
    assert steps_shown() == rl.COPY_STEPS


def test_the_comparison_shows_the_step_of_the_count(tmp_path):
    start_steps(100)
    rl.find_changes(make_context(tmp_path))
    assert steps_shown() == rl.COMPARE_STEPS


def test_the_server_shows_the_steps_of_the_count(server_folder, fake_server, tmp_path):
    server, _, _ = make_server(server_folder, fake_server)
    start_steps(100)
    server.stop()
    stopped = steps_shown()
    server.load_databases(make_working_copies(tmp_path))
    server.start_and_wait()
    assert stopped == rl.STOP_STEPS
    assert steps_shown() == rl.SERVER_START_STEPS == 4


def test_the_finished_databases_show_the_steps_of_the_count(server_folder, fake_server, tmp_path):
    server, _, _ = make_server(server_folder, fake_server)
    start_steps(100)
    server.write_finished_databases(tmp_path / "finished")
    copied = steps_shown()
    path = mixed_database(tmp_path)
    plex_sql.check_edited_database(path, {"lossless": 10}, expected_after(path))
    library_check = steps_shown() - copied
    check_database(path)
    blobs_check = steps_shown() - copied - library_check
    # The finished copies (copy and check of two files), the check of the library file, the check for leftovers
    # (one step, made by check_finished), and the check of the blobs file.
    assert (copied, library_check, blobs_check) == (4, 1, 1)
    assert copied + library_check + 1 + blobs_check == rl.FINISHED_STEPS


def run_with_fakes(tmp_path, monkeypatch, real_section, misnamed=False):
    """Run apply_changes on a fake client, with the SQL step replaced, and give the number of steps it showed."""
    scratch = FakeScratch()
    waits_that_record(monkeypatch, scratch.calls)
    context = make_context(tmp_path) if real_section else make_context(tmp_path, test_set_text=TEST_SET)
    context.scratch, context.client = scratch, scratch.client
    if not real_section:
        scratch.client.delete_polls = [None]
    snapshot = right_rebuild_snapshot(rl.build_targets(context)[0].expected)
    if misnamed:
        next(item for item in snapshot.of_type(rl.ARTIST_TYPE)).title = "Wrong"
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: snapshot)
    monkeypatch.setattr(lc, "apply_fill", lambda client, section, plan, progress=None: 0)
    monkeypatch.setattr(rl, "sleep", lambda seconds: None)
    monkeypatch.setattr(rl, "run_sql_step", lambda context, targets, sections: rl.SqlResult([], plex_sql.Deletions(), {}))
    changes = rl.find_changes(context)
    start_steps(100)
    rl.apply_changes(context, changes)
    return steps_shown()


def test_a_test_library_shows_the_steps_of_the_count(tmp_path, monkeypatch):
    shown = run_with_fakes(tmp_path, monkeypatch, real_section=False)
    assert shown == rl.SCAN_TEST_LIBRARY_STEPS + rl.MATCH_STEPS + rl.FILL_STEPS + rl.CHECK_STEPS


def test_a_run_that_renames_rows_shows_the_same_steps_as_a_run_that_does_not(tmp_path, monkeypatch):
    shown = run_with_fakes(tmp_path, monkeypatch, real_section=False, misnamed=True)
    assert shown == rl.SCAN_TEST_LIBRARY_STEPS + rl.MATCH_STEPS + rl.FILL_STEPS + rl.CHECK_STEPS


def test_a_real_library_shows_the_steps_of_the_count(tmp_path, monkeypatch):
    shown = run_with_fakes(tmp_path, monkeypatch, real_section=True)
    assert shown == rl.EMPTY_AND_SCAN_STEPS + rl.MATCH_STEPS + rl.FILL_STEPS + rl.CHECK_STEPS


def test_the_bars_of_the_steps_are_made_when_there_is_work(tmp_path, monkeypatch):
    scratch = FakeScratch()
    scratch.client.item_counts = {rl.TRACK_TYPE: 12, rl.ARTIST_TYPE: 1, rl.ALBUM_TYPE: 3}
    waits_that_record(monkeypatch, scratch.calls)
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, scratch.client
    start_steps(10)
    rl.empty_library(context, rl.build_targets(context)[0])
    rl.scan_library(context, rl.build_targets(context)[0], ["/a"])
    assert steps_shown() == 2


def test_the_sql_step_shows_the_steps_of_the_count(tmp_path):
    # The fake server does not make the steps of stopping, fetching, loading, and starting, so they are added here.
    scratch = FakeScratch(sources=sql_sources(tmp_path))
    context = make_context(tmp_path)
    context.scratch = scratch
    start_steps(100)
    rl.run_sql_step(context, [make_target()], [10])
    steps_of_the_server = sum(
        len(call[1]) if call[0] == "load_databases" else 1
        for call in scratch.calls if call[0] in ("stop", "fetch_database", "load_databases", "start_and_wait")
    )
    assert steps_shown() + steps_of_the_server == rl.SQL_STEPS


def test_the_sql_step_shows_the_same_steps_when_there_is_nothing_to_do(tmp_path):
    keep = tmp_path / "loaded"
    context = make_context(tmp_path)
    context.scratch = FakeScratch(sources=sql_sources(tmp_path), keep=keep)
    rl.run_sql_step(context, [make_target()], [10])
    context.scratch = FakeScratch(sources={"library": keep / "library", "blobs": keep / "blobs"})
    start_steps(100)
    result = rl.run_sql_step(context, [make_target()], [10])
    assert result.deleted == plex_sql.Deletions()
    assert steps_shown() + 6 == rl.SQL_STEPS


def test_a_notice_goes_to_the_log_and_not_to_the_terminal(monkeypatch, caplog):
    import plex_tagger_helper as helper
    terminal = make_terminal(monkeypatch)
    with caplog.at_level(logging.INFO):
        helper.show_notice("scan 1 of 2: /x", logging.getLogger("t"))
    assert "scan 1 of 2: /x" in caplog.text
    assert "scan 1 of 2" not in terminal.getvalue()


def test_the_terminal_gets_the_errors_and_not_the_warnings_of_a_run(tmp_path, monkeypatch):
    import plex_tagger_helper as helper
    seen = {}
    monkeypatch.setattr(helper.logging, "basicConfig", lambda **kwargs: seen.update(kwargs))
    helper.setup_logging("INFO", tmp_path / "run.log")
    console = [h for h in seen["handlers"] if type(h) is logging.StreamHandler]
    assert len(console) == 1 and console[0].level == logging.ERROR
    for handler in seen["handlers"]:
        handler.close()
