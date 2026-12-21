################################################################################
### test_progress_bars.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of the numbered progress bars: the helper (src/plex_tagger_helper.py),
### the count of the steps of a run (count_steps), and the ticks of each function
### that has a progress argument. That each run shows as many steps as the count
### says is tested in test_repair_library.py. Bars are drawn only when a test
### forces them on. No test uses a Plex server.
################################################################################

import io
import logging
import sys
from types import SimpleNamespace

import pytest

import library_compare as lc
import plex_tagger_helper as helper
import repair_library as rl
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
from test_library_compare import expected_of, right_snapshot
from test_scratch_server import make_server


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



def test_the_comparison_ticks_one_for_each_of_its_parts():
    findings = lc.Findings()
    _, ticks = ticks_of(lc.compare_library, right_snapshot(), expected_of(), findings)
    assert ticks == lc.COMPARE_CHECKS



################################################################################
### The waits
################################################################################

def test_a_wait_ticks_with_zero_at_each_poll(server_folder, fake_server):
    server, _, _ = make_server(server_folder, fake_server)
    answers = iter([False, False, False, True])
    ticks = []
    server.wait_until(lambda: next(answers), 60, "x", progress=ticks.append)
    assert ticks == [0, 0, 0]



################################################################################
### The count of the steps of a run, and the terminal
################################################################################

def test_the_count_of_each_kind_of_run():
    assert rl.count_steps(True) == rl.DRY_RUN_STEPS == 5
    assert rl.count_steps(False) == rl.LIVE_RUN_STEPS == 17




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
