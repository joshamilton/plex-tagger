################################################################################
### test_rebuild_library.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/rebuild_library.py: the dry run on a
### fake database and a fake catalog, the waits (with a clock that moves only
### when a program sleeps), the steps of the run in order on a fake client and a
### fake test server, and the report. The SQL step is tested with the real SQL
### on small files here and in test_plex_sql.py. No test uses a Plex server.
################################################################################

import contextlib
import shutil
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import sys

import pytest

import library_compare as lc
import plex_sql
import rebuild_library as rl
from plex_api import ALBUM_TYPE, ARTIST_TYPE, TRACK_TYPE, PlexServerError
from plex_changes import Change, RunContext
from test_plex_sql import delete_databases

from test_library_compare import (
    F1980,
    F2000,
    FCOMP,
    TRACKS,
    expected_of,
    make_library_database as build_plex_copy,
    right_snapshot,
    scanned_snapshot,
    track_row,
)

LOSSLESS_FOLDER = "/volume1/TheLibrary/Audio/Lossless"

################################################################################
### Helpers
################################################################################

class Ticker:
    """A clock that moves only when a program sleeps, so that waits take no real time."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def ticker(monkeypatch) -> Ticker:
    """Replace the pause and the clock of the run."""
    clock = Ticker()
    monkeypatch.setattr(rl, "sleep", clock.sleep)
    monkeypatch.setattr(rl, "clock", clock)
    return clock


def scripted(values):
    """A function that gives the values one after another, and then the last one again."""
    items = list(values)

    def next_value(*arguments, **keywords):
        return items.pop(0) if len(items) > 1 else items[0]

    return next_value


def make_catalog(path: Path, tracks, library: str = "Lossless") -> sqlite3.Connection:
    """Make a catalog database with the given catalog tracks."""
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE tracks (audio_md5 text, path text, last_seen text, artist text, album_artist text, "
        "album text, title text, date text, genre text, track_number text, disc_number text)"
    )
    for number, track in enumerate(tracks):
        connection.execute(
            "INSERT INTO tracks VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)",
            (str(number), f"/music/{library}/{track.path}", track.artist, track.album_artist, track.album,
             track.title, track.date, track.genre, track.track_number, track.disc_number),
        )
    connection.commit()
    return connection


def write_text(path: Path, text: str) -> Path:
    """Write a small text file and give its path."""
    path.write_text(text, encoding="utf-8")
    return path


def make_blobs(path: Path) -> Path:
    """Make a small blobs database: one blob of a media stream that is there (1) and one of a stream that is not (77)."""
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE blobs (id INTEGER PRIMARY KEY, linked_id integer, linked_type varchar(255), blob BLOB)")
    connection.execute("INSERT INTO blobs (linked_id, linked_type, blob) VALUES (1, 'media_stream', x'01'), (77, 'media_stream', x'02')")
    connection.commit()
    connection.close()
    return path


def make_context(tmp_path, tracks=None, extras_text="lossless: []\nlossy: []\n", test_set_text=None, sections=None, **options):
    """Make the context of a run on a fake database and a fake catalog (library lossless)."""
    copy = build_plex_copy(tmp_path / "library.db")
    copy.execute("CREATE TABLE section_locations (id integer primary key, library_section_id integer, root_path text)")
    copy.execute("INSERT INTO section_locations VALUES (1, 10, ?)", (LOSSLESS_FOLDER,))
    copy.commit()
    catalog = make_catalog(tmp_path / "lossless_catalog.db", TRACKS if tracks is None else tracks)
    arguments = SimpleNamespace(
        extra_folders_file=write_text(tmp_path / "extra.yml", extras_text),
        test_set=write_text(tmp_path / "set.yml", test_set_text) if test_set_text else None,
        keep_test_library=False,
        poll_seconds=30,
        scan_rounds=3,
        output_dir=tmp_path,
        data_dir=tmp_path / "data",
        **options,
    )
    paths = {"library": tmp_path / "library.db", "blobs": make_blobs(tmp_path / "blobs.db")}
    return RunContext(arguments, paths, "lossless", [10] if sections is None else sections, copy, catalog)


TEST_SET = f"name: pairs\nlibrary: lossless\nfolders:\n  - {LOSSLESS_FOLDER}/Rock/Rock\n"


def make_target(section: int = 10, extras=None) -> rl.Target:
    """A target made from the small catalog of test_library_compare."""
    expected = expected_of()
    return rl.Target(
        "lossless", "the lossless library", section, [LOSSLESS_FOLDER], extras or [], TRACKS, expected
    )


class FakeClient:
    """A stand-in for the Plex client that records every call in the list calls."""

    def __init__(self, calls=None) -> None:
        self.calls = [] if calls is None else calls
        self.gone: set[int] = set()
        self.sections = [{"title": "other"}]
        self.section_answers = [{"Location": [{"path": "/a"}, {"path": "/b"}]}]
        self.new_section = 25
        self.delete_polls: list = []
        self.item_counts: dict[int, int] = {}
        self.machine_identifier = "id1"

    def find_section(self, section):
        self.calls.append(("find_section", section))
        if self.delete_polls:
            answer = self.delete_polls.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return self.section_answers[0]

    def list_sections(self):
        return self.sections

    def count_items(self, section, item_type):
        return self.item_counts.get(item_type, 0)

    def create_music_section(self, name, folders):
        self.calls.append(("create_music_section", name, tuple(folders)))
        return self.new_section

    def set_section_folders(self, section, folders, timeout=None):
        self.calls.append(("set_section_folders", section, tuple(folders)))

    def scan_section(self, section):
        self.calls.append(("scan_section", section))

    def empty_trash(self, section):
        self.calls.append(("empty_trash", section))

    def delete_section(self, section):
        self.calls.append(("delete_section", section))

    def set_item_title(self, row_id, title):
        self.calls.append(("set_item_title", row_id, title))

    def merge_items(self, survivor, others):
        self.calls.append(("merge_items", survivor, tuple(others)))
        self.gone.update(others)

    def get_item(self, row_id):
        return None if row_id in self.gone else {"ratingKey": str(row_id)}

    def section_is_refreshing(self, section):
        return False

    def scan_folder(self, section, folder):
        self.calls.append(("scan_folder", section, folder))

    def get_machine_identifier(self):
        return self.machine_identifier

    def count_analyzed_tracks(self, section):
        return 0


class FakeScratch:
    """A stand-in for the test server that records every call in the list calls.

    Attributes:
        sources: The files that fetch_database copies, by label. Without a source it writes a few bytes.
        keep: A folder where load_databases keeps a copy of each file that it is given, by label
    """

    token = "fake-token"

    def __init__(self, calls=None, sources=None, keep=None) -> None:
        self.calls = [] if calls is None else calls
        self.client = FakeClient(self.calls)
        self.sources = sources or {}
        self.keep = keep
        self.database_dir = Path("/nowhere")
        self.started = "t1"
        self.start_times: list[str] = []

    def make_empty_folder(self):
        self.calls.append(("make_empty_folder",))
        return "/tmp/emptyloc"

    def soft_delete_counter(self):
        return None

    def stop(self, require_clean=True):
        self.calls.append(("stop",))

    def fetch_database(self, label, dest):
        self.calls.append(("fetch_database", label))
        if label in self.sources:
            shutil.copyfile(self.sources[label], dest)
        else:
            dest.write_bytes(b"database")

    def load_databases(self, sources):
        self.calls.append(("load_databases", tuple(sources)))
        if self.keep is not None:
            self.keep.mkdir(exist_ok=True)
            for label, source in sources.items():
                shutil.copyfile(source, self.keep / label)

    def start_and_wait(self):
        self.calls.append(("start_and_wait",))

    def stop_container(self, require_clean=True, progress=None):
        self.calls.append(("stop_container", require_clean))
        return True

    def start_container(self, progress=None):
        self.calls.append(("start_container",))

    def started_at(self):
        return self.start_times.pop(0) if self.start_times else self.started


def row_of(changes, name):
    """Find the row of the report with this name (the column item_type)."""
    return next((change for change in changes if change.item_type == name), None)

################################################################################
### The dry run
################################################################################

def test_the_dry_run_reports_the_rescan_the_fill_rows_and_the_prediction(tmp_path):
    context = make_context(tmp_path)
    changes = rl.find_changes(context)
    rescans = {name: row_of(changes, name) for name in ("rescan_track", "rescan_album", "rescan_artist")}
    assert [(row.count, row.method, row.status, row.message) for row in rescans.values()] == [
        (5, "api", "planned", ""), (3, "api", "planned", ""), (2, "api", "planned", "")]
    separate = row_of(changes, "separate_album")
    assert (separate.count, separate.method) == (1, "sql")
    assert row_of(changes, "merge_album").count is None and row_of(changes, "merge_album").message == ""
    assert row_of(changes, "lock").count is None and row_of(changes, "lock").message == ""
    for name in ("artist_title", "album_title", "merge_artist", "track_title", "track_number", "track_disc"):
        assert (row_of(changes, name).count, row_of(changes, name).method, row_of(changes, name).status) == (None, "api", "planned")
    assert row_of(changes, "track_date").count == 5
    assert row_of(changes, "track_artist").count == 5
    assert row_of(changes, "album_genres").count == 3
    assert row_of(changes, "artist_genres").count == 2
    assert row_of(changes, "track_genres").count == len([track for track in TRACKS if lc.track_genres(track)])
    assert row_of(changes, "lock").count is None
    assert {change.status for change in changes} == {"planned"}


def test_a_report_row_has_the_five_columns_and_no_library_column_and_no_row_is_twice_in_it(tmp_path):
    changes = rl.find_changes(make_context(tmp_path))
    assert all(isinstance(change, Change) for change in changes)
    assert not any(hasattr(change, "library") for change in changes)
    assert len({change.item_type for change in changes}) == len(changes)
    assert {change.method for change in changes} <= {"api", "sql"}


def test_the_dry_run_has_no_check_row_except_the_check_of_the_finished_databases(tmp_path):
    changes = rl.find_changes(make_context(tmp_path))
    assert [change.item_type for change in changes if change.item_type.startswith("check_")] == ["check_finished"]
    finished = row_of(changes, "check_finished")
    assert (finished.status, finished.method) == ("planned", "sql")
    assert row_of(changes, "missing_track") is None


def test_the_dry_run_counts_the_values_to_clear_in_the_copy_and_writes_a_row_only_above_zero(tmp_path):
    changes = rl.find_changes(make_context(tmp_path))
    cleared = {change.item_type: change.count for change in changes if change.item_type.startswith("clear_")}
    # Artist 1: summary and banner. Album 2: studio, rating, mood, country, thumb. Track 3: tagline, rating of the
    # content, two moods, and a style. The audience rating is 0 and so is not a value.
    assert cleared == {
        "clear_summary": 1, "clear_studio": 1, "clear_tagline": 1, "clear_content_rating": 1, "clear_rating": 1,
        "clear_mood": 2, "clear_style": 1, "clear_country": 1, "clear_picture": 2,
    }
    assert all(change.method == "api" and change.status == "planned" for change in changes if change.item_type.startswith("clear_"))


def test_the_dry_run_counts_the_rows_to_delete_in_the_copies(tmp_path):
    changes = rl.find_changes(make_context(tmp_path))
    counts = {change.item_type: (change.count, change.method, change.status) for change in changes if change.item_type.startswith("delete_")}
    assert counts == {
        "delete_settings": (2, "sql", "planned"),
        "delete_views": (2, "sql", "planned"),
        "delete_play_queue_items": (2, "sql", "planned"),
        "delete_play_queues": (2, "sql", "planned"),
        "delete_taggings": (1, "sql", "planned"),
        "delete_media": (1, "sql", "planned"),
        "delete_blobs": (1, "sql", "planned"),
    }
    assert {row.message for row in changes if row.item_type.startswith("delete_")} == {""}


def test_the_dry_run_changes_no_file(tmp_path):
    context = make_context(tmp_path)
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.suffix == ".db"}
    rl.find_changes(context)
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.suffix == ".db"} == before
    assert sorted(path.name for path in tmp_path.iterdir() if path.name.startswith("blobs")) == ["blobs.db"]


def test_the_dry_run_estimates_the_sort_titles_from_the_copy(tmp_path):
    changes = rl.find_changes(make_context(tmp_path))
    assert {row.item_type: row.count for row in changes if row.item_type.startswith("sort_title_")} == {
        "sort_title_artist": 0, "sort_title_album": 0, "sort_title_track": 1}


def test_the_rows_are_in_the_order_of_the_report(tmp_path):
    names = [change.item_type for change in rl.find_changes(make_context(tmp_path))]
    assert names[:10] == [
        "rescan_track", "rescan_album", "rescan_artist", "artist_title", "album_title", "merge_artist", "merge_album",
        "repair_guid", "separate_album", "track_title",
    ]
    assert names.index("track_disc") < names.index("track_artist") < names.index("track_date")
    assert names.index("track_date") < names.index("clear_summary") < names.index("lock") < names.index("delete_views")
    assert names[-1] == "check_finished"


def test_a_folder_whose_name_starts_with_a_dot_is_a_row_unless_the_config_file_lists_it(tmp_path):
    hidden = track(f"{F1980}/.old/[1990] Gem/01 - z.flac", album="Gem", title="z", date="1990", genre="Rock")
    context = make_context(tmp_path, TRACKS + [hidden])
    rows = [change for change in rl.find_changes(context) if change.item_type == "dot_folder"]
    assert [(row.count, row.status, row.method, row.message) for row in rows] == [(1, "skipped", "", f"{F1980}/.old")]
    listed = f"lossless:\n  - {LOSSLESS_FOLDER}/{F1980}/.old\nlossy: []\n"
    (tmp_path / "second").mkdir()
    context = make_context(tmp_path / "second", TRACKS + [hidden], extras_text=listed)
    assert row_of(rl.find_changes(context), "dot_folder") is None


def test_a_skipped_track_is_a_row_with_every_example(tmp_path):
    bad = [track(f"{F1980}/0{number} - bad.flac", title="bad", date="x") for number in range(1, 6)]
    context = make_context(tmp_path, TRACKS + bad)
    row = row_of(rl.find_changes(context), "skipped_track")
    assert (row.count, row.status, row.method) == (5, "skipped", "")
    assert row.message.count(" | ") == 4 and "bad.flac" in row.message


def track(path, **values):
    """A catalog track for a path, with the defaults of test_library_compare."""
    from test_library_compare import track as make_track
    return make_track(path, **values)


def test_a_missing_config_file_of_extra_folders_is_an_error(tmp_path):
    context = make_context(tmp_path)
    context.args.extra_folders_file = tmp_path / "nothing.yml"
    with pytest.raises(FileNotFoundError):
        rl.find_changes(context)


def test_an_extra_folder_without_a_catalog_track_is_an_error(tmp_path):
    context = make_context(tmp_path, extras_text=f"lossless:\n  - {LOSSLESS_FOLDER}/Rock/Rock/Nobody/.old\n")
    with pytest.raises(ValueError, match="no track below the extra folder"):
        rl.find_changes(context)


def test_a_library_with_two_music_sections_is_an_error(tmp_path):
    context = make_context(tmp_path, sections=[10, 11])
    with pytest.raises(ValueError, match="exactly one"):
        rl.find_changes(context)


def test_a_test_set_makes_one_target_with_its_own_name_and_no_comparison_with_the_copy(tmp_path):
    context = make_context(tmp_path, test_set_text=TEST_SET)
    targets = rl.build_targets(context)
    assert [(t.name, t.section, t.is_test, len(t.tracks)) for t in targets] == [("rebuild-test-pairs", 0, True, 4)]
    changes = rl.find_changes(context)
    assert row_of(changes, "rescan_track").count == 4 and row_of(changes, "rescan_track").message == ""
    assert row_of(changes, "missing_track") is None
    assert not [change for change in changes if change.item_type.startswith("clear_")]
    # The deletes cover the real section of the copy, so that the test shows the result on real play state.
    assert row_of(changes, "delete_settings").count == 2
    assert row_of(changes, "delete_views").count == 2


def test_a_test_set_keeps_only_the_tracks_below_its_folders(tmp_path):
    text = f"name: one\nlibrary: lossless\nfolders:\n  - {LOSSLESS_FOLDER}/{F2000}\n"
    context = make_context(tmp_path, test_set_text=text)
    assert [len(t.tracks) for t in rl.build_targets(context)] == [2]


def test_a_test_set_without_a_catalog_track_is_an_error(tmp_path):
    text = f"name: none\nlibrary: lossless\nfolders:\n  - {LOSSLESS_FOLDER}/Jazz\n"
    context = make_context(tmp_path, test_set_text=text)
    with pytest.raises(ValueError, match="no track below the folders"):
        rl.build_targets(context)


def test_a_test_set_for_a_library_that_is_left_out_is_an_error(tmp_path):
    text = f"name: lossy\nlibrary: lossy\nfolders:\n  - /volume1/TheLibrary/Audio/Lossy/Rock\n"
    context = make_context(tmp_path, test_set_text=text)
    with pytest.raises(ValueError, match="leaves out"):
        rl.build_targets(context)

################################################################################
### The waits
################################################################################

def test_a_scan_is_over_after_three_polls_in_a_row_that_show_no_scan(ticker, monkeypatch):
    client = SimpleNamespace(section_is_refreshing=scripted([True, True, False]), scan_section=pytest.fail)
    monkeypatch.setattr(rl, "read_counts", lambda client, section: (1, 1, 1))
    rl.wait_for_scan(client, 10, "test")
    assert ticker.now == rl.FIRST_WAIT_SECONDS + 5 * rl.POLL_SECONDS - rl.POLL_SECONDS


def test_a_library_that_is_empty_and_not_scanning_gets_one_scan_started(ticker, monkeypatch):
    started = []
    client = SimpleNamespace(section_is_refreshing=lambda section: False, scan_section=started.append)
    monkeypatch.setattr(rl, "read_counts", scripted([(0, 0, 0), (1, 1, 1)]))
    rl.wait_for_scan(client, 10, "test")
    assert started == [10]


def test_the_scan_of_an_empty_folder_is_not_started_again(ticker, monkeypatch):
    client = SimpleNamespace(section_is_refreshing=lambda section: False, scan_section=pytest.fail)
    monkeypatch.setattr(rl, "read_counts", lambda client, section: (0, 0, 0))
    rl.wait_for_scan(client, 10, "test", expect_items=False)


def test_a_scan_that_never_ends_is_an_error(ticker, monkeypatch):
    client = SimpleNamespace(section_is_refreshing=lambda section: True, scan_section=pytest.fail)
    monkeypatch.setattr(rl, "read_counts", lambda client, section: (1, 1, 1))
    with pytest.raises(PlexServerError, match="did not end"):
        rl.wait_for_scan(client, 10, "test")


def test_a_library_is_empty_when_the_counts_stay_zero_for_two_minutes(ticker, monkeypatch):
    monkeypatch.setattr(rl, "read_counts", scripted([(0, 0, 0), (1, 0, 0), (0, 0, 0)]))
    rl.wait_for_empty(None, 10, "test")
    # Zero at 0 s, one track at 30 s (the count starts again), zero from 60 s, and 120 s later it is empty.
    assert ticker.now == 180


def test_a_library_that_is_not_emptied_is_an_error(ticker, monkeypatch):
    monkeypatch.setattr(rl, "read_counts", lambda client, section: (1, 1, 1))
    with pytest.raises(PlexServerError, match="not empty"):
        rl.wait_for_empty(None, 10, "test")


def test_counts_are_stable_after_five_minutes_without_a_change(ticker, monkeypatch):
    monkeypatch.setattr(rl, "read_counts", scripted([(1, 1, 1), (2, 2, 2)]))
    assert rl.wait_for_stable_counts(None, 10, "test") == (2, 2, 2)
    assert ticker.now == rl.POLL_SECONDS + rl.COUNT_STABLE_SECONDS


def test_counts_that_keep_changing_are_an_error(ticker, monkeypatch):
    numbers = iter(range(10 ** 6))
    monkeypatch.setattr(rl, "read_counts", lambda client, section: (next(numbers), 0, 0))
    with pytest.raises(PlexServerError, match="did not settle"):
        rl.wait_for_stable_counts(None, 10, "test")

def failing_then(values, failures, status=None):
    """A function that raises PlexServerError the first times (with the status), and then gives the values."""
    state = {"calls": 0}
    after = scripted(values)

    def read(*arguments, **keywords):
        state["calls"] += 1
        if state["calls"] <= failures:
            raise PlexServerError("no answer in 30 seconds", status)
        return after()

    return read


def test_polls_that_fail_are_skipped_and_do_not_count_as_quiet(ticker, monkeypatch):
    client = SimpleNamespace(section_is_refreshing=lambda section: False, scan_section=pytest.fail)
    monkeypatch.setattr(rl, "read_counts", failing_then([(1, 1, 1)], failures=2))
    rl.wait_for_scan(client, 10, "test")
    # Two failed polls (30 s each), then three quiet polls (30 s apart).
    assert ticker.now == rl.FIRST_WAIT_SECONDS + 2 * rl.RETRY_SECONDS + 2 * rl.QUIET_POLL_SECONDS


def test_polls_that_fail_do_not_end_the_wait_for_an_empty_library(ticker, monkeypatch):
    monkeypatch.setattr(rl, "read_counts", failing_then([(0, 0, 0)], failures=3))
    rl.wait_for_empty(None, 10, "test")
    assert ticker.now == 3 * rl.RETRY_SECONDS + rl.ZERO_STABLE_SECONDS


def test_polls_that_fail_do_not_end_the_wait_for_stable_counts(ticker, monkeypatch):
    monkeypatch.setattr(rl, "read_counts", failing_then([(1, 1, 1)], failures=2))
    assert rl.wait_for_stable_counts(None, 10, "test") == (1, 1, 1)
    assert ticker.now == 2 * rl.RETRY_SECONDS + rl.COUNT_STABLE_SECONDS


def test_polls_that_fail_for_too_long_stop_the_wait(ticker, monkeypatch):
    monkeypatch.setattr(rl, "read_counts", failing_then([(1, 1, 1)], failures=10 ** 6))
    with pytest.raises(PlexServerError, match="no answer"):
        rl.wait_for_empty(None, 10, "test")
    assert rl.POLL_FAILURE_SECONDS <= ticker.now <= rl.POLL_FAILURE_SECONDS + rl.RETRY_SECONDS


def test_an_error_status_of_a_poll_stops_the_wait_at_once(ticker, monkeypatch):
    monkeypatch.setattr(rl, "read_counts", failing_then([(1, 1, 1)], failures=1, status=404))
    with pytest.raises(PlexServerError):
        rl.wait_for_empty(None, 10, "test")
    assert ticker.now == 0


def test_a_poll_that_is_answered_with_503_is_tried_again(ticker, monkeypatch):
    monkeypatch.setattr(rl, "read_counts", failing_then([(0, 0, 0)], failures=1, status=503))
    rl.wait_for_empty(None, 10, "test")


def test_a_long_poll_interval_is_used_while_the_library_scans_and_a_short_one_after(ticker, monkeypatch):
    client = SimpleNamespace(section_is_refreshing=scripted([True, True, False]), scan_section=pytest.fail)
    monkeypatch.setattr(rl, "read_counts", lambda client, section: (1, 1, 1))
    rl.wait_for_scan(client, 10, "test", poll_seconds=600)
    assert ticker.now == rl.FIRST_WAIT_SECONDS + 2 * 600 + 2 * rl.QUIET_POLL_SECONDS


def test_a_long_poll_interval_is_used_while_the_library_holds_items_and_a_short_one_when_it_is_empty(ticker, monkeypatch):
    monkeypatch.setattr(rl, "read_counts", scripted([(1, 1, 1), (0, 0, 0)]))
    rl.wait_for_empty(None, 10, "test", poll_seconds=600)
    assert ticker.now == 600 + rl.ZERO_STABLE_SECONDS


################################################################################
### The empty step, the scan step, and the test library
################################################################################

def waits_that_record(monkeypatch, calls, counts=(2, 41, 711)):
    """Replace the waits by functions that record that they were called."""
    monkeypatch.setattr(
        rl, "wait_for_scan",
        lambda client, section, what, expect_items=True, bar=None, poll_seconds=30, count_analyzed=None, quiet_poll_seconds=30, analysis_in_note=False: calls.append(("wait_for_scan", expect_items, what)),
    )
    monkeypatch.setattr(rl, "wait_for_empty", lambda client, section, what, bar=None, poll_seconds=30: calls.append(("wait_for_empty",)))
    monkeypatch.setattr(rl, "wait_for_stable_counts", lambda client, section, what, bar=None, poll_seconds=30: calls.append(("wait_for_stable_counts",)) or counts)


def test_a_library_is_emptied_by_pointing_it_at_an_empty_folder_and_emptying_the_trash(tmp_path, monkeypatch):
    scratch = FakeScratch()
    waits_that_record(monkeypatch, scratch.calls)
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, scratch.client
    folders = rl.empty_library(context, make_target())
    assert folders == ["/a", "/b"]
    assert scratch.calls == [
        ("find_section", 10), ("make_empty_folder",), ("set_section_folders", 10, ("/tmp/emptyloc",)),
        ("wait_for_scan", False, "the lossless library (empty folder)"), ("empty_trash", 10), ("wait_for_empty",),
    ]


class SlowFolderClient:
    """A client whose call that sets the folders runs for a few polls, then returns, or raises the given error."""

    def __init__(self, seconds=0.3, error=None):
        self.seconds, self.error, self.received = seconds, error, None

    def set_section_folders(self, section, folders, timeout=None):
        time.sleep(self.seconds)
        self.received = (section, tuple(folders), timeout)
        if self.error is not None:
            raise self.error


def test_the_call_that_sets_the_folders_is_waited_for_with_the_long_timeout_and_the_bar_is_set_at_each_poll(monkeypatch):
    client = SlowFolderClient()
    polls = []
    rl.set_folders_and_wait(client, 10, ["/x"], "lossless", on_poll=lambda: polls.append(1), poll_seconds=0.05)
    assert client.received == (10, ("/x",), rl.EMPTY_TIMEOUT_SECONDS)
    assert len(polls) >= 2


def test_an_error_status_of_the_call_that_sets_the_folders_is_raised(monkeypatch):
    client = SlowFolderClient(error=PlexServerError("PUT failed: 400", 400))
    with pytest.raises(PlexServerError, match="400"):
        rl.set_folders_and_wait(client, 10, ["/x"], "lossless", poll_seconds=0.05)


def test_a_call_that_sets_the_folders_and_gets_no_answer_is_a_warning_and_the_waits_decide(monkeypatch, caplog):
    client = SlowFolderClient(error=PlexServerError("PUT failed: no answer", None))
    rl.set_folders_and_wait(client, 10, ["/x"], "lossless", poll_seconds=0.05)
    assert "got no answer" in caplog.text


def test_a_count_that_fails_during_the_call_is_logged_and_ignored(monkeypatch, caplog):
    caplog.set_level("INFO")

    def failing():
        raise PlexServerError("busy", None)

    rl.set_folders_and_wait(SlowFolderClient(), 10, ["/x"], "lossless", on_poll=failing, poll_seconds=0.05)
    assert "a count failed" in caplog.text


def test_the_poll_seconds_of_the_run_reach_every_wait_of_the_empty_and_scan_steps(tmp_path, monkeypatch):
    scratch = FakeScratch()
    seen = []
    monkeypatch.setattr(rl, "wait_for_scan", lambda client, section, what, expect_items=True, bar=None, poll_seconds=None, count_analyzed=None: seen.append(poll_seconds))
    monkeypatch.setattr(rl, "wait_for_empty", lambda client, section, what, bar=None, poll_seconds=None: seen.append(poll_seconds))
    monkeypatch.setattr(rl, "wait_for_stable_counts", lambda client, section, what, bar=None, poll_seconds=None: seen.append(poll_seconds) or (1, 1, 5))
    context = make_context(tmp_path)
    context.args.poll_seconds = 600
    context.scratch, context.client = scratch, scratch.client
    rl.empty_library(context, make_target())
    rl.scan_library(context, make_target(), ["/a"])
    assert seen == [600] * 4


def test_a_library_that_the_server_does_not_have_is_an_error(tmp_path):
    scratch = FakeScratch()
    scratch.client.section_answers = [None]
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, scratch.client
    with pytest.raises(PlexServerError, match="has no library 10"):
        rl.empty_library(context, make_target())


def test_the_folders_are_set_again_with_the_extra_folders_each_once(tmp_path, monkeypatch):
    scratch = FakeScratch()
    waits_that_record(monkeypatch, scratch.calls)
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, scratch.client
    counts = rl.scan_library(context, make_target(extras=["/x", "/a"]), ["/a", "/b"])
    assert counts == (2, 41, 711)
    assert scratch.calls[0] == ("set_section_folders", 10, ("/a", "/b", "/x"))
    assert [call[0] for call in scratch.calls] == ["set_section_folders", "wait_for_scan", "wait_for_stable_counts"]


def test_a_test_library_is_made_with_the_folders_of_the_set_and_the_extra_folders(tmp_path, monkeypatch):
    scratch = FakeScratch()
    waits_that_record(monkeypatch, scratch.calls)
    context = make_context(tmp_path, test_set_text=TEST_SET)
    context.scratch, context.client = scratch, scratch.client
    target = rl.build_targets(context)[0]
    rl.create_test_library(context, target)
    assert target.section == 25
    assert scratch.calls[0] == ("create_music_section", "rebuild-test-pairs", (f"{LOSSLESS_FOLDER}/Rock/Rock",))


def test_a_test_library_with_a_name_that_is_taken_is_an_error(tmp_path):
    scratch = FakeScratch()
    scratch.client.sections = [{"title": "rebuild-test-pairs"}]
    context = make_context(tmp_path, test_set_text=TEST_SET)
    context.scratch, context.client = scratch, scratch.client
    with pytest.raises(PlexServerError, match="already has a library"):
        rl.create_test_library(context, rl.build_targets(context)[0])


def test_the_delete_of_a_test_library_waits_until_the_section_is_gone_and_ignores_errors_of_the_polls(tmp_path, ticker):
    scratch = FakeScratch()
    scratch.client.delete_polls = [PlexServerError("no answer"), PlexServerError("no answer"), {"key": "25"}, None]
    context = make_context(tmp_path)
    context.client = scratch.client
    target = make_target(section=25)
    rl.delete_test_library(context, target)
    assert ("delete_section", 25) in scratch.calls
    assert ticker.now == 4 * rl.POLL_SECONDS


def test_a_test_library_that_stays_is_an_error(tmp_path, ticker):
    scratch = FakeScratch()
    scratch.client.delete_polls = [{"key": "25"}]
    scratch.client.section_answers = [{"key": "25"}]
    context = make_context(tmp_path)
    context.client = scratch.client
    with pytest.raises(PlexServerError, match="was not deleted"):
        rl.delete_test_library(context, make_target(section=25))

################################################################################
### Rename artists and albums, and merge artist rows of one name
################################################################################

def row_named(snapshot, item_type, title):
    return next(item for item in snapshot.of_type(item_type) if item.title == title)


def snapshot_with_a_misnamed_artist_row():
    """The artist row of "Band" and a second row "Bandd" that holds the album [2000] Hits (row ids of the albums 10 and 11)."""
    snapshot = right_snapshot()
    band = row_named(snapshot, ARTIST_TYPE, "Band")
    second = lc.PlexItem(5, ARTIST_TYPE, 0, "Bandd", "Bandd", locked=set(band.locked))
    snapshot.items[5] = second
    later = next(album for album in snapshot.of_type(ALBUM_TYPE) if album.parent_id == band.row_id and album.date == "2000-01-01")
    later.parent_id = 5
    return snapshot, band, second, later


def test_artist_rows_that_have_one_name_after_the_renames_are_merged_into_the_lowest_row(tmp_path):
    snapshot, band, second, later = snapshot_with_a_misnamed_artist_row()
    matched = lc.match_tracks(snapshot, make_target().expected)
    plan = lc.plan_renames(snapshot, matched)
    assert plan.artists == {5: "Band"}
    client = FakeClient()
    context = make_context(tmp_path)
    context.client = client
    assert rl.rename_rows(context, snapshot, matched, plan) == 1
    assert client.calls == [("set_item_title", 5, "Band"), ("merge_items", band.row_id, (5,))]
    assert 5 not in snapshot.items and later.parent_id == band.row_id
    assert sorted(artist.title for artist in snapshot.of_type(ARTIST_TYPE)) == ["Band", "Va"]


def test_the_renames_are_sent_one_for_each_row_and_the_snapshot_holds_the_new_titles(tmp_path):
    snapshot = right_snapshot()
    album, artist = row_named(snapshot, ALBUM_TYPE, "Comp"), row_named(snapshot, ARTIST_TYPE, "Va")
    album.title, artist.title = "Wrong", "Vaa"
    matched = lc.match_tracks(snapshot, make_target().expected)
    client = FakeClient()
    context = make_context(tmp_path)
    context.client = client
    assert rl.rename_rows(context, snapshot, matched, lc.plan_renames(snapshot, matched)) == 0
    assert client.calls == [("set_item_title", artist.row_id, "Va"), ("set_item_title", album.row_id, "Comp")]
    assert (album.title, artist.title) == ("Comp", "Va")
    assert lc.plan_renames(snapshot, matched).call_count() == 0


def test_a_conflict_sends_no_rename_and_is_left_for_the_check(tmp_path, caplog):
    snapshot = right_snapshot()
    band = row_named(snapshot, ARTIST_TYPE, "Band")
    row_named(snapshot, ALBUM_TYPE, "Comp").parent_id = band.row_id
    band.title = "Neither"
    matched = lc.match_tracks(snapshot, make_target().expected)
    client = FakeClient()
    context = make_context(tmp_path)
    context.client = client
    plan = lc.plan_renames(snapshot, matched)
    assert rl.rename_rows(context, snapshot, matched, plan) == 0
    assert client.calls == [] and band.title == "Neither"
    assert "call for different names" in caplog.text


def test_an_artist_row_that_is_still_there_after_the_merge_is_an_error(tmp_path):
    snapshot, _, _, _ = snapshot_with_a_misnamed_artist_row()
    matched = lc.match_tracks(snapshot, make_target().expected)
    client = FakeClient()
    client.merge_items = lambda survivor, others: None
    context = make_context(tmp_path)
    context.client = client
    with pytest.raises(PlexServerError, match="artist row 5 of 'Band' is still there"):
        rl.rename_rows(context, snapshot, matched, lc.plan_renames(snapshot, matched))


def test_album_rows_of_one_folder_that_get_one_title_by_the_renames_are_found_as_plain_duplicates(tmp_path):
    snapshot = right_snapshot()
    band = row_named(snapshot, ARTIST_TYPE, "Band")
    first = next(album for album in snapshot.of_type(ALBUM_TYPE) if album.parent_id == band.row_id and album.date == "1980-01-01")
    extra = lc.PlexItem(13, ALBUM_TYPE, band.row_id, "Hist", "Hist", genres=list(first.genres), locked=set(first.locked))
    snapshot.items[13] = extra
    track_row(snapshot, f"{F1980}/02 - b.flac").parent_id = 13
    matched = lc.match_tracks(snapshot, make_target().expected)
    assert rl.find_plain_duplicate_groups(snapshot, matched) == []
    client = FakeClient()
    context = make_context(tmp_path)
    context.client = client
    rl.rename_rows(context, snapshot, matched, lc.plan_renames(snapshot, matched))
    groups = rl.find_plain_duplicate_groups(snapshot, matched)
    assert [(key[1], [row.row_id for row in rows]) for key, rows in groups] == [("Hits", [first.row_id, 13])]


def test_artist_rows_of_the_same_name_that_are_skipped_are_not_merged():
    skipped = track("Rock/Rock/Zed/[1980] Gone/01 - a.flac", artist="Zed", album="Gone", date="19xx")
    snapshot = right_snapshot(expected_of())
    snapshot.items[40] = lc.PlexItem(40, ARTIST_TYPE, 0, "Zed", "Zed")
    snapshot.items[41] = lc.PlexItem(41, ARTIST_TYPE, 0, "Zed", "Zed")
    snapshot.items[42] = lc.PlexItem(42, ALBUM_TYPE, 40, "Gone", "Gone")
    snapshot.items[900] = lc.PlexItem(900, TRACK_TYPE, 42, "a", "a", index=1, path=skipped.path)
    matched = lc.match_tracks(snapshot, expected_of(TRACKS + [skipped]))
    assert {40} <= matched.skipped_ids
    assert rl.find_artist_merges(snapshot, matched, {}) == []


def test_the_calls_of_the_rename_step_are_the_renames_and_the_batches_of_artist_merges():
    snapshot, _, _, _ = snapshot_with_a_misnamed_artist_row()
    matched = lc.match_tracks(snapshot, make_target().expected)
    plan = lc.plan_renames(snapshot, matched)
    assert rl.count_rename_calls(snapshot, matched, plan) == 2


################################################################################
### Merge plain duplicates
################################################################################

def snapshot_with_duplicates():
    """Two rows of one folder (11 and 13) and a row of another folder (12), each with one track."""
    snapshot = right_snapshot()
    rows = {item.row_id: item for item in snapshot.of_type(ALBUM_TYPE)}
    first = rows[10]
    for row_id, path in ((13, f"{F1980}/02 - b.flac"),):
        copy = SimpleNamespace(**first.__dict__)
        snapshot.items[row_id] = lc.PlexItem(
            row_id, ALBUM_TYPE, first.parent_id, first.title, first.title_sort, genres=list(first.genres), locked=set(first.locked)
        )
        track_row(snapshot, path).parent_id = row_id
    return snapshot


def test_rows_that_hold_only_the_same_folder_are_merged_into_the_lowest_row(tmp_path):
    snapshot = snapshot_with_duplicates()
    matched = lc.match_tracks(snapshot, make_target().expected)
    client = FakeClient()
    context = make_context(tmp_path)
    context.client = client
    assert rl.merge_plain_duplicates(context, snapshot, matched) == 1
    assert client.calls[0] == ("merge_items", 10, (13,))


def test_a_merge_that_leaves_a_row_behind_is_an_error(tmp_path):
    snapshot = snapshot_with_duplicates()
    matched = lc.match_tracks(snapshot, make_target().expected)
    client = FakeClient()
    client.merge_items = lambda survivor, others: None
    context = make_context(tmp_path)
    context.client = client
    with pytest.raises(PlexServerError, match="still there"):
        rl.merge_plain_duplicates(context, snapshot, matched)


def test_rows_of_different_folders_are_not_merged(tmp_path):
    snapshot = right_snapshot()
    client = FakeClient()
    context = make_context(tmp_path)
    context.client = client
    assert rl.merge_plain_duplicates(context, snapshot, lc.match_tracks(snapshot, make_target().expected)) == 0
    assert client.calls == []

################################################################################
### The SQL step
################################################################################

def sql_sources(tmp_path):
    """Real small files for the SQL step: music in section 10, another library in section 30, and a blobs database."""
    source = tmp_path / "source"
    source.mkdir()
    library, blobs = delete_databases(source)
    return {"library": library, "blobs": blobs}


def test_the_sql_step_edits_copies_of_both_files_and_loads_them(tmp_path):
    scratch = FakeScratch(sources=sql_sources(tmp_path), keep=tmp_path / "loaded")
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, "the old client"
    result = rl.run_sql_step(context, [make_target()], [10])
    assert [call[0] for call in scratch.calls] == ["stop", "fetch_database", "fetch_database", "load_databases", "start_and_wait"]
    assert scratch.calls[3] == ("load_databases", ("library", "blobs"))
    assert result.separations == []
    assert result.deleted == plex_sql.Deletions(
        settings=3, views=2, play_queue_items=3, play_queues=2, taggings=1, media_items=1, media_parts=2, media_streams=2,
        blobs=3,
    )
    assert result.views == {10: 2}
    assert context.client is scratch.client and context.state["server_stopped"] is False
    assert list((tmp_path / "data" / rl.WORK_FOLDER_NAME).iterdir()) == []
    loaded = sqlite3.connect(tmp_path / "loaded" / "library")
    assert loaded.execute("SELECT COUNT(*) FROM metadata_item_views").fetchone()[0] == 2
    assert loaded.execute("SELECT COUNT(*) FROM metadata_item_settings").fetchone()[0] == 2
    assert sqlite3.connect(tmp_path / "loaded" / "blobs").execute("SELECT COUNT(*) FROM blobs").fetchone()[0] == 3


def test_a_run_on_one_library_leaves_the_sections_and_the_play_state_of_the_other_library_unchanged(tmp_path):
    # The files hold both libraries: the music section 10 (the library of the run) and the section 30 (the other one).
    sources = sql_sources(tmp_path)
    scratch = FakeScratch(sources=sources, keep=tmp_path / "loaded")
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, "the old client"
    before = sqlite3.connect(sources["library"])
    rows_before = before.execute("SELECT id, parent_id, title FROM metadata_items WHERE library_section_id = 30 ORDER BY id").fetchall()
    before.close()
    rl.run_sql_step(context, [make_target()], [10])
    loaded = sqlite3.connect(tmp_path / "loaded" / "library")
    # The rows of the other section are the same, and so are its plays, its settings, and its queue item.
    assert loaded.execute("SELECT id, parent_id, title FROM metadata_items WHERE library_section_id = 30 ORDER BY id").fetchall() == rows_before
    assert loaded.execute("SELECT COUNT(*) FROM metadata_item_views WHERE library_section_id = 30").fetchone()[0] == 1
    assert loaded.execute("SELECT COUNT(*) FROM metadata_item_settings WHERE guid LIKE '%31/-1/1%'").fetchone()[0] == 1
    assert loaded.execute("SELECT COUNT(*) FROM play_queue_items WHERE metadata_item_id = 40").fetchone()[0] == 2
    # The play state of the library of the run is gone.
    assert loaded.execute("SELECT COUNT(*) FROM metadata_item_views WHERE library_section_id = 10").fetchone()[0] == 0


def test_the_files_of_the_server_stay_as_they_are_until_the_checks_pass(tmp_path, monkeypatch):
    sources = sql_sources(tmp_path)
    before = {label: path.read_bytes() for label, path in sources.items()}
    scratch = FakeScratch(sources=sources, keep=tmp_path / "loaded")
    monkeypatch.setattr(plex_sql, "check_deletions", lambda connection, music, measure, deleted, progress=None: ["a row is left"])
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, "the old client"
    with pytest.raises(ValueError, match="keeps its own files.*a row is left"):
        rl.run_sql_step(context, [make_target()], [10])
    assert "load_databases" not in [call[0] for call in scratch.calls]
    assert context.client == "the old client" and context.state["server_stopped"] is True
    assert {label: path.read_bytes() for label, path in sources.items()} == before


def test_a_problem_in_the_blobs_database_is_never_loaded(tmp_path, monkeypatch):
    scratch = FakeScratch(sources=sql_sources(tmp_path))
    monkeypatch.setattr(plex_sql, "edit_blobs", lambda blobs, library, progress=None: (0, ["a blob is left"]))
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, "the old client"
    with pytest.raises(ValueError, match="a blob is left"):
        rl.run_sql_step(context, [make_target()], [10])
    assert "load_databases" not in [call[0] for call in scratch.calls]


def test_the_count_of_album_rows_that_is_expected_includes_the_rows_that_a_separation_made(tmp_path, monkeypatch):
    separation = plex_sql.Separation("lossless", 10, "Band", "Hits", F2000, 11, 12, True, [1, 2])
    monkeypatch.setattr(plex_sql, "plan_separations", lambda connection, section, library: [separation])
    monkeypatch.setattr(plex_sql, "separate_albums", lambda connection, separations, progress=None: None)
    seen = {}

    def check(path, sections, expected_counts):
        seen.update(sections=dict(sections), counts=dict(expected_counts))
        return []

    monkeypatch.setattr(plex_sql, "check_edited_database", check)
    scratch = FakeScratch(sources=sql_sources(tmp_path))
    context = make_context(tmp_path)
    context.scratch = scratch
    result = rl.run_sql_step(context, [make_target()], [10])
    assert result.separations == [separation]
    assert seen["sections"] == {"lossless": 10} and seen["counts"][(10, ALBUM_TYPE)] == 2


def test_a_second_run_of_the_sql_step_deletes_nothing(tmp_path):
    sources = sql_sources(tmp_path)
    keep = tmp_path / "loaded"
    first = FakeScratch(sources=sources, keep=keep)
    context = make_context(tmp_path)
    context.scratch = first
    rl.run_sql_step(context, [make_target()], [10])
    second = FakeScratch(sources={"library": keep / "library", "blobs": keep / "blobs"})
    context.scratch = second
    result = rl.run_sql_step(context, [make_target()], [10])
    assert result.deleted == plex_sql.Deletions()

################################################################################
### The fill step and the check step
################################################################################

def test_the_fill_sends_the_calls_and_puts_the_real_counts_into_the_report(tmp_path, monkeypatch):
    from test_library_compare import RecordingClient
    snapshot = scanned_snapshot()
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: snapshot)
    client = RecordingClient()
    context = make_context(tmp_path)
    context.client = client
    target = make_target()
    changes = rl.find_changes(context)
    rl.fill_library(context, target, changes)
    assert client.calls
    track_date = row_of(changes, "track_date")
    assert (track_date.status, track_date.count, track_date.method, track_date.message) == ("applied", 5, "api", "")
    assert row_of(changes, "album_genres").count == 3
    assert row_of(changes, "artist_genres").count == 2
    assert row_of(changes, "track_genres").status == "applied"
    assert row_of(changes, "lock").status == "applied"
    assert row_of(changes, "sort_title_track").status == "applied"
    assert len({change.item_type for change in changes}) == len(changes)


def test_a_clear_row_that_the_dry_run_predicted_gets_the_real_count_even_when_it_is_zero(tmp_path, monkeypatch):
    from test_library_compare import RecordingClient
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: right_snapshot())
    context = make_context(tmp_path)
    context.client = RecordingClient()
    changes = rl.find_changes(context)
    assert row_of(changes, "clear_summary").count == 1
    rl.fill_library(context, make_target(), changes)
    assert (row_of(changes, "clear_summary").count, row_of(changes, "clear_summary").status) == (0, "applied")


def test_the_fill_of_a_library_that_is_right_sends_nothing(tmp_path, monkeypatch):
    from test_library_compare import RecordingClient
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: right_snapshot())
    client = RecordingClient()
    context = make_context(tmp_path)
    context.client = client
    changes = []
    rl.fill_library(context, make_target(), changes)
    assert client.calls == [] and changes == []


def test_the_final_check_passes_on_a_library_that_is_right(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: right_snapshot())
    context = make_context(tmp_path)
    context.client = FakeClient()
    rows, snapshot = rl.check_library(context, make_target())
    assert rows == []
    assert len(snapshot.of_type(TRACK_TYPE)) == 5


def test_the_final_check_fails_on_a_value_that_plex_does_not_hold(tmp_path, monkeypatch):
    snapshot = right_snapshot()
    track_row(snapshot, f"{F1980}/01 - a.flac").title = "wrong"
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: snapshot)
    context = make_context(tmp_path)
    context.client = FakeClient()
    rows, _ = rl.check_library(context, make_target())
    status = {row.item_type: row.status for row in rows}
    assert status["check_track_title"] == "failed" and set(status.values()) == {"failed"}
    assert {row.method for row in rows} == {"api"}


def test_the_final_check_fails_when_a_second_plan_would_still_send_a_call(tmp_path, monkeypatch):
    snapshot = right_snapshot()
    snapshot.items[10].locked.discard("year")
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: snapshot)
    context = make_context(tmp_path)
    context.client = FakeClient()
    rows, _ = rl.check_library(context, make_target())
    assert {row.item_type: row.status for row in rows}["check_second_plan"] == "failed"


def test_a_value_that_must_be_empty_is_a_failed_check_with_examples(tmp_path, monkeypatch):
    snapshot = right_snapshot()
    snapshot.items[10].extras = {"summary": ["A biography"]}
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: snapshot)
    context = make_context(tmp_path)
    context.client = FakeClient()
    rows, _ = rl.check_library(context, make_target())
    row = next(row for row in rows if row.item_type == "check_empty_field")
    assert (row.count, row.status) == (1, "failed")
    assert "summary=A biography" in row.message and " -> " in row.message


def test_a_track_without_a_partner_is_reported_and_never_fails_the_run():
    findings = lc.Findings()
    findings.add("missing_track", "track", "a/b.flac", "not in Plex", "in the catalog")
    findings.add("dot_folder", "catalog", "dot_folder", "x/.old", "listed")
    rows = rl.finding_rows(findings)
    assert [(row.item_type, row.count, row.method, row.status) for row in rows] == [
        ("missing_track", 1, "", "skipped"), ("dot_folder", 1, "", "skipped")]
    assert rows[0].message == "a/b.flac: not in Plex -> in the catalog"

################################################################################
### The rows of the report
################################################################################

def test_a_row_is_updated_in_place_and_a_new_row_is_added():
    changes = [Change("merge_album", 0, "api", "planned", "x")]
    first = rl.set_row(changes, "merge_album", 3, "api", "applied")
    assert first is changes[0] and (first.count, first.status, first.message) == (3, "applied", "")
    rl.set_row(changes, "track_date", 1)
    assert [(change.item_type, change.count) for change in changes] == [("merge_album", 3), ("track_date", 1)]


def test_the_rows_are_sorted_by_the_order_of_the_report():
    changes = [
        Change("check_finished", 0, "sql"), Change("track_date", 1, "api"),
        Change("check_track_title", 1, "api", "failed"), Change("delete_settings", 1, "sql"),
        Change("rescan_track", 1, "api"), Change("check_album_rows", 1, "api", "failed"),
    ]
    rl.sort_rows(changes)
    assert [change.item_type for change in changes] == [
        "rescan_track", "track_date", "delete_settings", "check_album_rows", "check_track_title", "check_finished",
    ]


def test_the_delete_rows_hold_one_row_for_each_table_and_one_for_the_plays_of_the_library():
    deletions = plex_sql.Deletions(settings=5, views=9, play_queue_items=2, play_queues=1, taggings=3, media_items=1, media_parts=2, media_streams=3, blobs=4)
    rows = rl.deletion_rows([10, 25], deletions, {10: 4, 25: 1}, "applied")
    assert [(row.item_type, row.count) for row in rows] == [
        ("delete_settings", 5), ("delete_play_queue_items", 2), ("delete_play_queues", 1), ("delete_taggings", 3),
        ("delete_media", 6), ("delete_blobs", 4), ("delete_views", 5),
    ]
    assert {row.method for row in rows} == {"sql"} and {row.status for row in rows} == {"applied"}


def test_the_sql_step_covers_the_music_sections_and_the_test_library(tmp_path):
    context = make_context(tmp_path, test_set_text=TEST_SET)
    target = rl.build_targets(context)[0]
    assert rl.music_sections(context, [target]) == [10]
    target.section = 25
    assert rl.music_sections(context, [target]) == [10, 25]
    assert context.sections == [10]

################################################################################
### The whole run on a fake server
################################################################################

def run_apply(tmp_path, monkeypatch, snapshot=None, **options):
    """Run apply_changes on a test set with a fake client. Returns (context, changes, calls)."""
    scratch = FakeScratch()
    calls = scratch.calls
    waits_that_record(monkeypatch, calls)
    context = make_context(tmp_path, test_set_text=TEST_SET, **options)
    context.scratch, context.client = scratch, scratch.client
    scratch.client.delete_polls = [None]
    target = rl.build_targets(context)[0]
    state = snapshot or right_snapshot(target.expected)
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: state)
    monkeypatch.setattr(lc, "apply_fill", lambda client, section, plan, progress=None: calls.append(("apply_fill",)) or 0)
    monkeypatch.setattr(rl, "sleep", lambda seconds: None)

    def sql_step(context, targets, sections):
        calls.append(("run_sql_step", sections))
        return rl.SqlResult([], plex_sql.Deletions(settings=2, views=2), {10: 2})

    monkeypatch.setattr(rl, "run_sql_step", sql_step)
    changes = rl.find_changes(context)
    return context, changes, calls


def test_a_run_on_a_test_set_makes_the_library_checks_it_and_deletes_it(tmp_path, monkeypatch):
    context, changes, calls = run_apply(tmp_path, monkeypatch)
    assert rl.apply_changes(context, changes) is True
    names = [call[0] for call in calls]
    assert names.index("create_music_section") < names.index("run_sql_step") < names.index("apply_fill") < names.index("delete_section")
    assert ("run_sql_step", [10, 25]) in calls
    assert row_of(changes, "rescan_track").status == "applied"
    separate = row_of(changes, "separate_album")
    assert (separate.count, separate.status, separate.method) == (0, "applied", "sql")
    assert (row_of(changes, "delete_settings").count, row_of(changes, "delete_settings").status) == (2, "applied")
    assert row_of(changes, "delete_blobs").count == 0
    finished = row_of(changes, "check_finished")
    assert (finished.status, finished.message) == ("skipped", "")
    assert context.state["rebuild_sections"] == {}
    assert context.state["rebuild_counts"]["lossless"] == (1, 2, 4)
    assert not [change for change in changes if change.status == "planned"]


def test_a_run_renames_the_rows_that_differ_and_puts_the_counts_into_the_report(tmp_path, monkeypatch):
    snapshot = right_snapshot(expected_of(TRACKS[:4]))
    older = next(album for album in snapshot.of_type(ALBUM_TYPE) if album.date == "1980-01-01")
    older.title = "Hitz"
    context, changes, calls = run_apply(tmp_path, monkeypatch, snapshot=snapshot)
    assert rl.apply_changes(context, changes) is True
    assert ("set_item_title", older.row_id, "Hits") in calls
    names = [call[0] for call in calls]
    assert names.index("set_item_title") < names.index("run_sql_step")
    rows = {name: (row_of(changes, name).count, row_of(changes, name).status, row_of(changes, name).method)
            for name in ("artist_title", "album_title", "merge_artist")}
    assert rows == {"artist_title": (0, "applied", "api"), "album_title": (1, "applied", "api"), "merge_artist": (0, "applied", "api")}


def test_a_run_without_a_difference_sends_no_rename_and_reports_zero(tmp_path, monkeypatch):
    context, changes, calls = run_apply(tmp_path, monkeypatch)
    assert rl.apply_changes(context, changes) is True
    assert "set_item_title" not in [call[0] for call in calls]
    assert [row_of(changes, name).count for name in ("artist_title", "album_title", "merge_artist")] == [0, 0, 0]


def test_the_report_of_a_run_has_the_rows_of_the_dry_run_and_no_row_twice(tmp_path, monkeypatch):
    context, changes, _ = run_apply(tmp_path, monkeypatch)
    before = {change.item_type for change in changes}
    rl.apply_changes(context, changes)
    after = [change.item_type for change in changes]
    assert len(set(after)) == len(after)
    assert before - set(after) <= {item for item in before if item.startswith("clear_")}


def test_a_run_on_a_test_set_without_keep_test_library_skips_the_check_of_the_finished_databases(tmp_path, monkeypatch):
    context, changes, calls = run_apply(tmp_path, monkeypatch)
    assert rl.apply_changes(context, changes) is True
    assert row_of(changes, "check_finished").status == "skipped"
    assert context.state["rebuild_sections"] == {}


def test_a_run_on_a_test_set_with_keep_test_library_prepares_the_check_of_the_finished_databases(tmp_path, monkeypatch):
    context, changes, calls = run_apply(tmp_path, monkeypatch)
    context.args.keep_test_library = True
    assert rl.apply_changes(context, changes) is True
    # The row waits for check_finished, which runs after the server is stopped. The section is the test library.
    assert row_of(changes, "check_finished").status == "planned"
    assert context.state["rebuild_sections"] == {"lossless": 25}
    assert context.state["rebuild_counts"]["lossless"] == (1, 2, 4)


def test_the_test_library_stays_with_keep_test_library(tmp_path, monkeypatch):
    context, changes, calls = run_apply(tmp_path, monkeypatch)
    context.args.keep_test_library = True
    rl.apply_changes(context, changes)
    assert "delete_section" not in [call[0] for call in calls]


def test_a_run_whose_check_fails_returns_false_and_still_deletes_the_test_library(tmp_path, monkeypatch):
    snapshot = right_snapshot()
    track_row(snapshot, f"{F1980}/01 - a.flac").title = "wrong"
    context, changes, calls = run_apply(tmp_path, monkeypatch, snapshot=snapshot)
    assert rl.apply_changes(context, changes) is False
    assert "delete_section" in [call[0] for call in calls]
    assert any(change.item_type == "check_track_title" and change.status == "failed" for change in changes)


def test_a_run_that_stops_marks_the_first_planned_row_failed_and_deletes_the_test_library(tmp_path, monkeypatch):
    context, changes, calls = run_apply(tmp_path, monkeypatch)

    def fail(*arguments, **keywords):
        raise PlexServerError("the scan failed")

    monkeypatch.setattr(lc, "read_snapshot_from_server", fail)
    with pytest.raises(PlexServerError, match="the scan failed"):
        rl.apply_changes(context, changes)
    failed = [change for change in changes if change.status == "failed"]
    assert [(change.item_type, change.message) for change in failed] == [("artist_title", "the scan failed")]
    assert row_of(changes, "check_finished").status == "planned"
    assert "delete_section" in [call[0] for call in calls]


def test_the_token_is_removed_from_the_message_of_a_failed_row(tmp_path, monkeypatch):
    context, changes, _ = run_apply(tmp_path, monkeypatch)

    def fail(*arguments, **keywords):
        raise PlexServerError(f"GET failed with {context.scratch.token} in it")

    monkeypatch.setattr(lc, "read_snapshot_from_server", fail)
    with pytest.raises(PlexServerError):
        rl.apply_changes(context, changes)
    message = next(change.message for change in changes if change.status == "failed")
    assert "fake-token" not in message and "[token removed]" in message


def test_a_test_library_is_not_deleted_while_the_server_is_stopped_for_sql(tmp_path, monkeypatch):
    context, changes, calls = run_apply(tmp_path, monkeypatch)

    def fail_with_a_stopped_server(context, targets, sections):
        # The SQL step stops the server and its checks fail, so the server stays stopped.
        context.state["server_stopped"] = True
        raise ValueError("checks failed")

    monkeypatch.setattr(rl, "run_sql_step", fail_with_a_stopped_server)
    with pytest.raises(ValueError, match="checks failed"):
        rl.apply_changes(context, changes)
    assert "delete_section" not in [call[0] for call in calls]


def test_a_test_library_that_was_never_made_is_not_deleted(tmp_path, monkeypatch):
    context, changes, calls = run_apply(tmp_path, monkeypatch)
    context.client.sections = [{"title": "rebuild-test-pairs"}]
    with pytest.raises(PlexServerError, match="already has a library"):
        rl.apply_changes(context, changes)
    assert "delete_section" not in [call[0] for call in calls]


def test_a_run_on_a_real_section_empties_scans_and_keeps_the_section(tmp_path, monkeypatch):
    scratch = FakeScratch()
    calls = scratch.calls
    waits_that_record(monkeypatch, calls)
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, scratch.client
    snapshot = right_snapshot(rl.build_targets(context)[0].expected)
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: snapshot)
    monkeypatch.setattr(lc, "apply_fill", lambda client, section, plan, progress=None: 0)
    monkeypatch.setattr(
        rl, "run_sql_step", lambda context, targets, sections: calls.append(("run_sql_step", sections)) or rl.SqlResult([], plex_sql.Deletions(), {})
    )
    changes = rl.find_changes(context)
    assert rl.apply_changes(context, changes) is True
    names = [call[0] for call in calls]
    assert names.index("make_empty_folder") < names.index("empty_trash") < names.index("wait_for_stable_counts") < names.index("run_sql_step")
    assert ("set_section_folders", 10, ("/a", "/b")) in calls
    assert ("run_sql_step", [10]) in calls
    assert "delete_section" not in names
    assert context.state["rebuild_sections"] == {"lossless": 10}
    # A real run leaves the row of the finished databases to the check of the finished databases.
    assert row_of(changes, "check_finished").status == "planned"

################################################################################
### The check of the finished databases
################################################################################

def finished_context(tmp_path, monkeypatch, problems=None, leftovers=None, blobs_ok=True):
    """A context with the rows of a dry run, and the checks of the finished databases replaced."""
    context = make_context(tmp_path)
    context.report = rl.find_changes(context)
    context.state = {"rebuild_sections": {"lossless": 10}, "rebuild_counts": {"lossless": (2, 3, 5)}}
    seen = {}

    def check(path, sections, expected_counts):
        seen.update(path=path, sections=sections, counts=dict(expected_counts))
        return list(problems or [])

    monkeypatch.setattr(plex_sql, "check_edited_database", check)
    monkeypatch.setattr(plex_sql, "check_no_leftovers", lambda library, blobs, music, progress=None: seen.update(music=music, blobs=blobs) or list(leftovers or []))
    monkeypatch.setattr(rl, "check_database", lambda path: blobs_ok)
    return context, seen


def test_a_finished_database_is_checked_with_the_counts_of_the_last_check(tmp_path, monkeypatch):
    context, seen = finished_context(tmp_path, monkeypatch)
    rows = rl.check_finished(context, tmp_path / "finished")
    assert seen["path"] == tmp_path / "finished" / "com.plexapp.plugins.library.db"
    assert seen["blobs"] == tmp_path / "finished" / "com.plexapp.plugins.library.blobs.db"
    assert seen["sections"] == {"lossless": 10} and seen["music"] == [10]
    assert [seen["counts"][(10, item_type)] for item_type in (ARTIST_TYPE, ALBUM_TYPE, TRACK_TYPE)] == [2, 3, 5]
    assert [(row.item_type, row.status, row.method) for row in rows] == [("check_finished", "applied", "sql")]
    assert rows[0] is row_of(context.report, "check_finished") and len(context.report) == len({c.item_type for c in context.report})


def test_a_kept_test_library_is_counted_as_a_section_of_the_finished_check(tmp_path, monkeypatch):
    context, seen = finished_context(tmp_path, monkeypatch)
    context.state = {"rebuild_sections": {"lossless": 25}, "rebuild_counts": {"lossless": (1, 2, 4)}}
    rows = rl.check_finished(context, tmp_path)
    assert seen["sections"] == {"lossless": 25}
    # The leftovers are searched in the real section and in the test library, which the deletes covered.
    assert seen["music"] == [10, 25]
    assert [seen["counts"][(25, item_type)] for item_type in (ARTIST_TYPE, ALBUM_TYPE, TRACK_TYPE)] == [1, 2, 4]
    assert rows[0].status == "applied"


def test_a_finished_database_with_a_problem_is_a_failed_row(tmp_path, monkeypatch):
    context, _ = finished_context(tmp_path, monkeypatch, problems=["a trigger is missing"])
    rows = rl.check_finished(context, tmp_path)
    assert (rows[0].status, rows[0].count, rows[0].message) == ("failed", 1, "a trigger is missing")


def test_play_state_or_a_row_without_an_item_in_the_finished_databases_is_a_failed_row(tmp_path, monkeypatch):
    context, _ = finished_context(tmp_path, monkeypatch, leftovers=["3 row(s) of settings are left that must be deleted"])
    rows = rl.check_finished(context, tmp_path)
    assert (rows[0].status, rows[0].count) == ("failed", 1) and "settings are left" in rows[0].message


def test_a_blobs_file_that_fails_the_check_of_the_file_is_a_failed_row(tmp_path, monkeypatch):
    context, _ = finished_context(tmp_path, monkeypatch, blobs_ok=False)
    assert "blobs file failed" in rl.check_finished(context, tmp_path)[0].message


def test_a_run_on_a_test_library_has_no_finished_database_to_check(tmp_path):
    context = make_context(tmp_path)
    context.state = {"rebuild_sections": {}}
    assert rl.check_finished(context, tmp_path) == []


def test_a_problem_and_a_failed_check_keep_every_example():
    findings = lc.Findings()
    for number in range(5):
        findings.add("missing_track", "track", f"a/{number}.flac", "in Plex", "not in the catalog")
        findings.add("track_title", "track", f"a/{number}.flac", "x", "y")
    rows = {row.item_type: row for row in rl.finding_rows(findings)}
    assert rows["missing_track"].message.count(" | ") == 4 and rows["check_track_title"].message.count(" | ") == 4


def test_the_progress_bar_follows_the_number_of_tracks_during_a_scan(ticker, monkeypatch):
    seen = []

    class Bar:
        n = 0

        def refresh(self):
            seen.append(self.n)

    client = SimpleNamespace(section_is_refreshing=scripted([True, True, False, False, False]), scan_section=pytest.fail)
    monkeypatch.setattr(rl, "read_counts", scripted([(1, 1, 10), (1, 1, 40), (1, 1, 50), (1, 1, 50), (1, 1, 50)]))
    rl.wait_for_scan(client, 10, "test", bar=Bar())
    assert seen == [10, 40, 50, 50, 50]
    rl.show_progress(None, 5)


################################################################################
### Locks off
################################################################################

def test_the_dry_run_writes_the_row_unlock_with_locks_off_and_the_row_lock_with_locks_on(tmp_path):
    (tmp_path / "on").mkdir()
    (tmp_path / "off").mkdir()
    names_on = {change.item_type for change in rl.find_changes(make_context(tmp_path / "on", locks="on"))}
    names_off = {change.item_type for change in rl.find_changes(make_context(tmp_path / "off", locks="off"))}
    assert "lock" in names_on and "unlock" not in names_on
    assert "unlock" in names_off and "lock" not in names_off


def test_the_fill_with_locks_off_unlocks_what_is_locked_and_reports_it(tmp_path, monkeypatch):
    from test_library_compare import RecordingClient
    snapshot = right_snapshot()
    for item in snapshot.items.values():
        item.locked = set()
    snapshot.items[10].locked = {"year", "originallyAvailableAt"}
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: snapshot)
    client = RecordingClient()
    context = make_context(tmp_path, locks="off")
    context.client = client
    changes = rl.find_changes(context)
    rl.fill_library(context, make_target(), changes)
    assert [call[0] for call in client.calls] == ["lock"]
    assert (row_of(changes, "unlock").status, row_of(changes, "unlock").count) == ("applied", 1)
    assert not [change for change in changes if change.item_type == "lock"]


def test_the_final_check_with_locks_off_fails_when_a_lock_remains(tmp_path, monkeypatch):
    snapshot = right_snapshot()
    for item in snapshot.items.values():
        item.locked = set()
    snapshot.items[10].locked = {"year"}
    monkeypatch.setattr(lc, "read_snapshot_from_server", lambda client, section, library, progress=None: snapshot)
    context = make_context(tmp_path, locks="off")
    context.client = FakeClient()
    rows, _ = rl.check_library(context, make_target())
    assert {row.item_type: row.status for row in rows}["check_second_plan"] == "failed"


class AnalysisBar:
    """A bar that keeps what the wait sets: its total, its text, and the numbers it was set to."""

    def __init__(self, total):
        self.total = total
        self.desc = "Step 12 of 40  Scanning the lossy library "
        self.n = 0
        self.seen = []

    def reset(self, total=None):
        self.total, self.n = total, 0
        self.seen.append("reset")

    def set_description_str(self, text):
        self.desc = text

    def refresh(self):
        self.seen.append(self.n)


def test_the_analysis_after_a_scan_gets_its_own_progress_in_the_bar_and_the_log(ticker, monkeypatch, caplog):
    bar = AnalysisBar(100)
    client = SimpleNamespace(section_is_refreshing=scripted([True] * 5 + [False]), scan_section=pytest.fail)
    monkeypatch.setattr(rl, "read_counts", scripted([(1, 1, 60), (1, 1, 100), (1, 1, 100), (1, 1, 100), (1, 1, 100), (1, 1, 100)]))
    analyzed = scripted([0, 30, 100])
    with caplog.at_level("INFO"):
        rl.wait_for_scan(client, 10, "test", bar=bar, poll_seconds=30, count_analyzed=analyzed)
    # The scan is seen at 60 and 100 tracks. The track count is the same at the third poll, so the bar starts again.
    assert bar.seen[:3] == [60, 100, "reset"] and bar.total == 100
    assert "Analyzing the lossy library" in bar.desc
    lines = [record.getMessage() for record in caplog.records]
    assert "test: scanning; 1 artists, 1 albums, 60 tracks" in lines
    assert "test: analyzing; 0 of 100 tracks (0%), no rate yet" in lines
    assert any(line.startswith("test: analyzing; 30 of 100 tracks (30%), 1.0 per second, about 1 minute left") for line in lines)
    assert any("all tracks are analyzed; waiting for Plex to finish" in line for line in lines)


def test_each_poll_of_a_scan_logs_the_write_ahead_log_of_a_client_with_a_database_file(ticker, monkeypatch, caplog, tmp_path):
    (tmp_path / "library.db-wal").write_bytes(b"x" * 3 * 1024 * 1024)
    client = SimpleNamespace(
        section_is_refreshing=scripted([True, False, False, False]), scan_section=pytest.fail,
        database_file=tmp_path / "library.db",
    )
    monkeypatch.setattr(rl, "read_counts", lambda client, section: (1, 1, 5))
    with caplog.at_level("INFO"):
        rl.wait_for_scan(client, 10, "test")
    lines = [record.getMessage() for record in caplog.records]
    assert "test: scanning; 1 artists, 1 albums, 5 tracks; write-ahead log 3 MiB" in lines
    assert "test: quiet; 1 artists, 1 albums, 5 tracks; write-ahead log 3 MiB" in lines


def test_a_scan_without_a_count_of_analyzed_tracks_never_asks_for_one(ticker, monkeypatch):
    client = SimpleNamespace(section_is_refreshing=scripted([True, True, False]), scan_section=pytest.fail)
    monkeypatch.setattr(rl, "read_counts", lambda client, section: (1, 1, 1))
    rl.wait_for_scan(client, 10, "test")


def test_the_time_left_of_the_analysis_is_written_in_minutes():
    clock = rl.ProgressClock(total=1000, first_done=0, started_at=0)
    assert clock.describe(100, 100) == "analyzing; 100 of 1000 tracks (10%), 1.0 per second, about 15 minutes left"
    assert clock.describe(0, 0) == "analyzing; 0 of 1000 tracks (0%), no rate yet"
    assert clock.describe(990, 100) == "analyzing; 990 of 1000 tracks (99%), 9.9 per second, about 1 second left"
    assert clock.describe(900, 100) == "analyzing; 900 of 1000 tracks (90%), 9.0 per second, about 11 seconds left"


def test_the_wait_for_stable_counts_writes_a_line_at_its_start_and_at_every_poll(ticker, monkeypatch, caplog):
    monkeypatch.setattr(rl, "read_counts", scripted([(1, 1, 1), (2, 2, 2)]))
    with caplog.at_level("INFO"):
        rl.wait_for_stable_counts(None, 10, "test")
    lines = [record.getMessage() for record in caplog.records]
    assert lines[0] == "test: the scan has ended; waiting 300 seconds for the counts to stay the same"
    assert "starts again" in lines[1]
    assert lines[2] == "test: settling; the counts are unchanged for 30 of 300 seconds"
    assert len(lines) == 2 + rl.COUNT_STABLE_SECONDS // rl.QUIET_POLL_SECONDS - 1


def test_the_start_of_the_wait_for_stable_counts_is_in_the_log_and_not_on_the_screen(ticker, monkeypatch, capsys, caplog):
    monkeypatch.setattr(rl, "read_counts", lambda client, section: (1, 1, 1))
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    with caplog.at_level("INFO"):
        rl.wait_for_stable_counts(None, 10, "test")
    assert "test: the scan has ended; waiting 300 seconds for the counts to stay the same" in caplog.text
    assert capsys.readouterr().err == ""


class CountingLog:
    """A stand-in for the counter of soft deletes: each update gives the next number, or raises an error."""

    def __init__(self, numbers):
        self.numbers = list(numbers)

    def update(self):
        number = self.numbers.pop(0)
        if isinstance(number, Exception):
            raise number
        return number


def test_the_soft_delete_sets_the_bar_and_the_log_from_the_log_of_the_test_server(ticker, caplog):
    bar = AnalysisBar(1000)
    client = SimpleNamespace(count_items=lambda section, item_type: pytest.fail("the API count is not used"))
    poll = rl.make_soft_delete_poll(CountingLog([200, 600]), bar, 1000, "lib", client, 10)
    with caplog.at_level("INFO"):
        ticker.sleep(100)
        poll()
        ticker.sleep(100)
        poll()
    assert bar.n == 600
    lines = [record.getMessage() for record in caplog.records]
    assert lines[0] == "lib: marking items as deleted; 200 of 1000 items (20%), 2.0 per second, about 7 minutes left"
    assert lines[1].startswith("lib: marking items as deleted; 600 of 1000 items (60%), 3.0 per second, about 2 minutes left")


def test_the_soft_delete_falls_back_to_the_track_count_when_there_is_no_log(ticker):
    bar = AnalysisBar(10)
    client = SimpleNamespace(count_items=lambda section, item_type: 7)
    rl.make_soft_delete_poll(None, bar, 10, "lib", client, 10)()
    assert bar.n == 3


def test_a_log_that_cannot_be_read_is_reported_once_and_the_track_count_takes_over(ticker, caplog):
    bar = AnalysisBar(10)
    client = SimpleNamespace(count_items=lambda section, item_type: 8)
    poll = rl.make_soft_delete_poll(CountingLog([OSError("gone")]), bar, 10, "lib", client, 10)
    with caplog.at_level("WARNING"):
        poll()
        poll()
    assert bar.n == 2 and caplog.text.count("cannot be read") == 1


def test_the_emptying_bar_starts_again_for_the_removal_of_the_trash(tmp_path, monkeypatch):
    scratch = FakeScratch()
    scratch.client.item_counts = {10: 50}
    seen = []

    class StepBar(AnalysisBar):
        def reset(self, total=None):
            seen.append(("reset", total, self.desc))
            super().reset(total)

    bar = StepBar(50)
    bar.desc = "Step 11 of 40  Emptying the lossless library "
    monkeypatch.setattr(rl, "step_or_note", contextlib.contextmanager(lambda *a, **k: (yield bar)))
    waits_that_record(monkeypatch, scratch.calls)
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, scratch.client
    rl.empty_library(context, make_target())
    assert seen == [("reset", 50, "Step 11 of 40  Emptying the lossless library ")]
    assert "Removing" in bar.desc


def test_the_removal_of_the_trash_logs_the_rate_and_the_time_left(ticker, monkeypatch, caplog):
    bar = AnalysisBar(1000)
    monkeypatch.setattr(rl, "read_counts", scripted([(5, 9, 1000), (5, 9, 700), (5, 9, 400), (0, 0, 0)]))
    with caplog.at_level("INFO"):
        rl.wait_for_empty(None, 10, "lib", bar=bar)
    lines = [record.getMessage() for record in caplog.records]
    assert lines[0] == "lib: removing the trash; 0 of 1000 tracks (0%), no rate yet; 5 artists, 9 albums, 1000 tracks left"
    assert lines[1] == "lib: removing the trash; 300 of 1000 tracks (30%), 10.0 per second, about 1 minute left; 5 artists, 9 albums, 700 tracks left"
    assert "all tracks are removed; waiting for Plex to finish; 0 artists, 0 albums, 0 tracks left" in lines[3]


################################################################################
### The scan step: rescan the folders that lack tracks
################################################################################

PRESENT_ALL_BUT = 2  # the number of catalog tracks that the fake server lacks


def rescan_setup(tmp_path, monkeypatch, stable, present, rounds=3):
    """Make a run on a fake server whose scan finds fewer tracks than the catalog (5 tracks).

    Args:
        stable: The counts that each wait_for_stable_counts gives, in order
        present: The set of catalog paths that Plex holds at each read of the stopped server, in order
        rounds: The value of --scan-rounds
    """
    scratch = FakeScratch()
    scratch.client.item_counts = {ARTIST_TYPE: 1, ALBUM_TYPE: 1, TRACK_TYPE: 3}
    context = make_context(tmp_path)
    context.args.scan_rounds = rounds
    context.scratch, context.client = scratch, scratch.client
    context.state.update(machine_identifier="id1", server_started_at="t1")
    stable_answers, present_answers = list(stable), list(present)
    monkeypatch.setattr(rl, "wait_for_scan", lambda *args, **kwargs: scratch.calls.append(("wait_for_scan",)))
    monkeypatch.setattr(rl, "wait_for_stable_counts", lambda *args, **kwargs: stable_answers.pop(0))
    monkeypatch.setattr(plex_sql, "read_track_paths", lambda *args: present_answers.pop(0))
    return context, scratch


def paths_of_target():
    return sorted(make_target().expected.tracks)


def test_a_short_scan_is_scanned_again_for_the_folder_that_lacks_tracks_and_ends_when_none_is_missing(tmp_path, monkeypatch):
    paths = paths_of_target()
    context, scratch = rescan_setup(tmp_path, monkeypatch, [(1, 1, 3), (2, 3, 5)], [set(paths[:3])])
    counts = rl.scan_library(context, make_target(), ["/a", "/b"])
    assert counts == (2, 3, 5)
    folder = "/volume1/TheLibrary/Audio/Lossless"
    assert ("scan_folder", 10, folder) in scratch.calls
    names = [call[0] for call in scratch.calls]
    assert names.index("stop_container") < names.index("start_container") < names.index("scan_folder")
    assert context.client is scratch.client


def test_a_complete_scan_makes_no_rescan_and_does_not_stop_the_server(tmp_path, monkeypatch):
    context, scratch = rescan_setup(tmp_path, monkeypatch, [(2, 3, 5)], [])
    assert rl.scan_library(context, make_target(), ["/a", "/b"]) == (2, 3, 5)
    assert not [call for call in scratch.calls if call[0] in ("stop_container", "scan_folder")]


def test_a_rescan_that_adds_no_track_stops_the_run(tmp_path, monkeypatch):
    paths = paths_of_target()
    context, _ = rescan_setup(tmp_path, monkeypatch, [(1, 1, 3), (1, 1, 3)], [set(paths[:3])])
    with pytest.raises(PlexServerError, match="the rescan added no track"):
        rl.scan_library(context, make_target(), ["/a", "/b"])


def test_with_zero_rounds_a_short_scan_stops_at_once_and_writes_the_missing_tracks(tmp_path, monkeypatch):
    paths = paths_of_target()
    context, scratch = rescan_setup(tmp_path, monkeypatch, [(1, 1, 3)], [set(paths[:3])], rounds=0)
    with pytest.raises(PlexServerError, match=r"3 of 5 tracks \(2 missing\)"):
        rl.scan_library(context, make_target(), ["/a", "/b"])
    assert "scan_folder" not in [call[0] for call in scratch.calls]
    lines = (tmp_path / rl.MISSING_TRACKS_FILE_NAME).read_text().splitlines()
    assert lines[0] == "path,reason"
    assert sorted(line.split(",")[0] for line in lines[1:]) == paths[3:]
    assert context.state["server_stopped"] is True


def test_a_library_that_is_still_short_after_the_rounds_stops_the_run_with_the_folders(tmp_path, monkeypatch):
    paths = paths_of_target()
    context, _ = rescan_setup(tmp_path, monkeypatch, [(1, 1, 3), (1, 2, 4)], [set(paths[:3]), set(paths[:4])], rounds=1)
    with pytest.raises(PlexServerError, match=r"4 of 5 tracks \(1 missing\).*Folders that lack tracks: \(library folder\)"):
        rl.scan_library(context, make_target(), ["/a", "/b"])
    assert len((tmp_path / rl.MISSING_TRACKS_FILE_NAME).read_text().splitlines()) == 2


def test_no_scan_is_sent_when_the_server_reports_another_identifier(tmp_path, monkeypatch):
    paths = paths_of_target()
    context, scratch = rescan_setup(tmp_path, monkeypatch, [(1, 1, 3)], [set(paths[:3])])
    scratch.client.machine_identifier = "other"
    with pytest.raises(PlexServerError, match="check 1"):
        rl.scan_library(context, make_target(), ["/a", "/b"])
    assert "scan_folder" not in [call[0] for call in scratch.calls]


def test_no_scan_is_sent_when_the_container_started_at_another_time(tmp_path, monkeypatch):
    paths = paths_of_target()
    context, scratch = rescan_setup(tmp_path, monkeypatch, [(1, 1, 3)], [set(paths[:3])])
    # The run records "t1" after its own start. Someone else starts the container before the check.
    scratch.start_times = ["t1", "t2"]
    with pytest.raises(PlexServerError, match="check 2"):
        rl.scan_library(context, make_target(), ["/a", "/b"])
    assert "scan_folder" not in [call[0] for call in scratch.calls]


def test_no_scan_is_sent_when_the_folders_of_the_library_are_not_the_ones_of_the_run(tmp_path, monkeypatch):
    paths = paths_of_target()
    context, scratch = rescan_setup(tmp_path, monkeypatch, [(1, 1, 3)], [set(paths[:3])])
    scratch.client.section_answers = [{"Location": [{"path": "/elsewhere"}]}]
    with pytest.raises(PlexServerError, match="check 3"):
        rl.scan_library(context, make_target(), ["/a", "/b"])


def test_no_scan_is_sent_when_the_counts_are_lower_than_at_the_last_poll(tmp_path, monkeypatch):
    paths = paths_of_target()
    context, scratch = rescan_setup(tmp_path, monkeypatch, [(1, 1, 3)], [set(paths[:3])])
    scratch.client.item_counts = {ARTIST_TYPE: 0, ALBUM_TYPE: 0, TRACK_TYPE: 0}
    with pytest.raises(PlexServerError, match="check 4"):
        rl.scan_library(context, make_target(), ["/a", "/b"])

################################################################################
### The folders of the rescans
################################################################################

def test_a_folder_with_more_tracks_than_the_batch_is_cut_into_its_sub_folders():
    paths = ["A/x/1", "A/x/2", "A/y/1", "A/y/2", "A/z", "B/1"]
    units = rl.split_scan_folder("", paths, 3)
    assert [(unit.folder, unit.paths) for unit in units] == [
        ("A", ["A/z"]), ("A/x", ["A/x/1", "A/x/2"]), ("A/y", ["A/y/1", "A/y/2"]), ("B", ["B/1"]),
    ]


def test_a_library_that_fits_in_one_batch_is_one_unit_for_the_whole_library():
    assert [(unit.folder, len(unit.paths)) for unit in rl.split_scan_folder("", ["A/1", "B/1"], 15000)] == [("", 2)]


def test_a_chain_of_single_folders_is_followed_down_to_the_folders_that_fit():
    paths = [f"A/B/{name}/{number}" for name in "xy" for number in (1, 2)]
    assert [unit.folder for unit in rl.split_scan_folder("", paths, 2)] == ["A/B/x", "A/B/y"]


def test_the_tracks_below_an_extra_folder_belong_to_the_extra_folder_and_not_to_its_parent():
    expected = SimpleNamespace(tracks={"Rock/a/1": 0, "Rock/a/2": 0, "Rock/.extra/1": 0, "Rock/.extra/2": 0}, skipped={})
    target = rl.Target("lossless", "x", 10, [LOSSLESS_FOLDER], [f"{LOSSLESS_FOLDER}/Rock/.extra"], [], expected)
    units = rl.plan_scan_units(target, max_tracks=2)
    assert [(unit.folder, unit.paths) for unit in units] == [
        ("", ["Rock/a/1", "Rock/a/2"]), ("Rock/.extra", ["Rock/.extra/1", "Rock/.extra/2"]),
    ]


def target_of_paths(paths, extras=None):
    expected = SimpleNamespace(tracks={path: 0 for path in paths}, skipped={})
    return rl.Target("lossless", "the lossless library", 10, [LOSSLESS_FOLDER], extras or [], [], expected)


def test_a_library_that_is_cut_into_units_gives_the_unit_folders_with_the_deepest_first():
    paths = [f"{genre}/{artist}/{number}" for genre in "AB" for artist in "xy" for number in (1, 2)]
    target = target_of_paths(paths)
    assert rl.plan_unit_folders(target, [LOSSLESS_FOLDER], max_tracks=4) == [
        f"{LOSSLESS_FOLDER}/A", f"{LOSSLESS_FOLDER}/B",
    ]
    assert rl.plan_unit_folders(target, [LOSSLESS_FOLDER], max_tracks=2) == [
        f"{LOSSLESS_FOLDER}/A/x", f"{LOSSLESS_FOLDER}/A/y", f"{LOSSLESS_FOLDER}/B/x", f"{LOSSLESS_FOLDER}/B/y",
    ]


def test_a_folder_that_holds_tracks_directly_is_a_unit_after_the_folders_below_it():
    paths = ["A/direct1", "A/direct2", "A/x/1", "A/y/1", "A/y/2"]
    folders = rl.plan_unit_folders(target_of_paths(paths), [LOSSLESS_FOLDER], max_tracks=2)
    assert folders == [f"{LOSSLESS_FOLDER}/A/x", f"{LOSSLESS_FOLDER}/A/y", f"{LOSSLESS_FOLDER}/A"]


def test_a_library_that_fits_in_one_batch_is_not_cut_into_units():
    assert rl.plan_unit_folders(target_of_paths(["A/1", "B/1"]), [LOSSLESS_FOLDER]) == []


def test_extra_folders_alone_are_not_units():
    extras = [f"{LOSSLESS_FOLDER}/Rock/.extra"]
    target = target_of_paths(["Rock/a/1", "Rock/a/2", "Rock/.extra/1", "Rock/.extra/2"], extras)
    assert rl.plan_unit_folders(target, [LOSSLESS_FOLDER] + extras, max_tracks=2) == []


def test_a_unit_that_lies_in_no_folder_of_the_library_gives_no_units():
    paths = ["A/x/1", "A/x/2", "A/y/1", "A/y/2"]
    assert rl.plan_unit_folders(target_of_paths(paths), ["/elsewhere"], max_tracks=2) == []


def test_a_folder_below_another_folder_of_the_list_is_dropped():
    assert rl.keep_outer_folders(["/a/b/c", "/a/b", "/d", "/a/bc"]) == ["/a/b", "/d", "/a/bc"]


def test_a_library_in_units_adds_the_folders_one_at_a_time_and_ends_with_the_real_folders(tmp_path, monkeypatch):
    scratch = FakeScratch()
    waits_that_record(monkeypatch, scratch.calls)
    original = rl.plan_scan_units
    monkeypatch.setattr(rl, "plan_scan_units", lambda target, max_tracks=0: original(target, 2))
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, scratch.client
    target = target_of_paths(["A/x/1", "A/x/2", "A/y/1", "A/y/2", "A/direct"])
    counts = rl.scan_library(context, target, [LOSSLESS_FOLDER])
    assert counts == (2, 41, 711)
    assert [call for call in scratch.calls if call[0] != "wait_for_stable_counts"] == [
        ("set_section_folders", 10, (f"{LOSSLESS_FOLDER}/A/x",)),
        ("wait_for_scan", True, f"the lossless library ({LOSSLESS_FOLDER}/A/x)"),
        ("set_section_folders", 10, (f"{LOSSLESS_FOLDER}/A/x", f"{LOSSLESS_FOLDER}/A/y")),
        ("wait_for_scan", True, f"the lossless library ({LOSSLESS_FOLDER}/A/y)"),
        ("set_section_folders", 10, (f"{LOSSLESS_FOLDER}/A",)),
        ("wait_for_scan", True, f"the lossless library ({LOSSLESS_FOLDER}/A)"),
        ("set_section_folders", 10, (LOSSLESS_FOLDER,)),
        ("wait_for_scan", True, "the lossless library"),
    ]


def test_the_write_ahead_log_is_in_the_log_of_a_poll_only_for_a_client_with_a_database_file(tmp_path):
    database = tmp_path / "library.db"
    assert rl.describe_write_ahead_log(SimpleNamespace()) == ""
    assert rl.describe_write_ahead_log(SimpleNamespace(database_file=None)) == ""
    assert rl.describe_write_ahead_log(SimpleNamespace(database_file=database)) == ""
    (tmp_path / "library.db-wal").write_bytes(b"x" * 5 * 1024 * 1024)
    assert rl.describe_write_ahead_log(SimpleNamespace(database_file=database)) == "; write-ahead log 5 MiB"


def test_the_batch_is_40000_tracks():
    assert rl.SCAN_BATCH_TRACKS == 40000

################################################################################
### The file of the missing tracks
################################################################################

def test_the_missing_tracks_of_a_finding_go_to_their_own_file_and_the_row_shows_the_first_20(tmp_path):
    findings = lc.Findings()
    for number in range(30):
        findings.add("missing_track", "track", f"Rock/{number:02d}.flac", "not in Plex", "in the catalog")
    rows = rl.finding_rows(findings, tmp_path)
    assert len(rows) == 1 and rows[0].count == 30 and rows[0].status == "skipped"
    assert rows[0].message.count("Rock/") == 20
    assert "and 10 more" in rows[0].message and rl.MISSING_TRACKS_FILE_NAME in rows[0].message
    assert len((tmp_path / rl.MISSING_TRACKS_FILE_NAME).read_text().splitlines()) == 31


def test_without_an_output_folder_every_example_is_in_the_row():
    findings = lc.Findings()
    for number in range(30):
        findings.add("missing_track", "track", f"Rock/{number:02d}.flac", "not in Plex", "in the catalog")
    assert rl.finding_rows(findings)[0].message.count("Rock/") == 30


def test_the_units_of_a_scan_show_the_analysis_as_a_note_and_the_last_wait_as_a_bar(tmp_path, monkeypatch):
    seen = []
    scratch = FakeScratch()
    waits_that_record(monkeypatch, scratch.calls)
    monkeypatch.setattr(
        rl, "wait_for_scan",
        lambda client, section, what, expect_items=True, bar=None, poll_seconds=30, count_analyzed=None, quiet_poll_seconds=30, analysis_in_note=False: seen.append((what, analysis_in_note)),
    )
    original = rl.plan_scan_units
    monkeypatch.setattr(rl, "plan_scan_units", lambda target, max_tracks=0: original(target, 2))
    context = make_context(tmp_path)
    context.scratch, context.client = scratch, scratch.client
    target = target_of_paths(["A/x/1", "A/x/2", "A/y/1", "A/y/2", "A/direct"])
    rl.scan_library(context, target, [LOSSLESS_FOLDER])
    assert [(what.endswith(")"), in_note) for what, in_note in seen] == [(True, True)] * 3 + [(False, False)]


def test_a_wait_without_the_analysis_keeps_the_total_and_the_text_of_the_bar_while_the_count_grows(ticker, monkeypatch):
    bar = AnalysisBar(1000)
    bar.desc = "Step 12 of 40  Scanning the lossless library "
    client = SimpleNamespace(section_is_refreshing=scripted([True] * 4 + [False] * 3), scan_section=pytest.fail)
    monkeypatch.setattr(rl, "read_counts", scripted([(1, 1, 60), (1, 1, 100), (1, 1, 100), (1, 1, 150), (1, 1, 150), (1, 1, 150), (1, 1, 150)]))
    rl.wait_for_scan(client, 10, "test", bar=bar, poll_seconds=30)
    assert "reset" not in bar.seen
    assert bar.total == 1000 and "Scanning the lossless library" in bar.desc
    assert bar.seen[:4] == [60, 100, 100, 150]


def test_a_wait_with_the_analysis_in_a_note_keeps_the_total_and_the_text_of_the_bar_and_logs_the_analysis(ticker, monkeypatch, caplog):
    bar = AnalysisBar(1000)
    bar.desc = "Step 12 of 40  Scanning the lossless library "
    bar.notes = []
    bar.set_postfix_str = lambda text, refresh=True: bar.notes.append(text)
    client = SimpleNamespace(section_is_refreshing=scripted([True] * 5 + [False] * 3), scan_section=pytest.fail)
    monkeypatch.setattr(rl, "read_counts", scripted([(1, 1, 60), (1, 1, 100), (1, 1, 100), (1, 1, 100), (1, 1, 100), (1, 1, 100), (1, 1, 100), (1, 1, 100)]))
    with caplog.at_level("INFO"):
        rl.wait_for_scan(client, 10, "test", bar=bar, poll_seconds=30, count_analyzed=scripted([0, 40, 100]), analysis_in_note=True)
    assert "reset" not in bar.seen
    assert bar.total == 1000 and "Scanning the lossless library" in bar.desc
    assert "analyzing 40 of 100" in bar.notes and bar.notes[-1] == ""
    assert any("analyzing; 40 of 100 tracks (40%)" in record.getMessage() for record in caplog.records)
