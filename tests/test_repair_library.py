################################################################################
### test_repair_library.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/repair_library.py: the parts of the checks, the folders that a
### scan reads, and whole runs on a small library. The live run uses a fake test
### server (no Docker, no Plex) whose SQLite is a standard SQLite, so it runs every
### step: load, read, plan, repair, check through a fake API, check against the
### catalog, and write the finished databases.
################################################################################

import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

import library_compare as lc
import library_plan as lp
import plex_sql
import plex_sqlite
import plex_tagger_helper as helper
import repair_library as rl
from plex_changes import Change
from library_compare import ALBUM_TYPE, ARTIST_TYPE, TRACK_TYPE
from plex_tagger_helper import DATABASE_FILES, copy_file, step_bar

from conftest import LOSSLESS_FOLDER, build_blobs, build_database, build_plex_library
from test_library_plan import CATALOG, F1990, faulty_rows

################################################################################
### Files of a run
################################################################################

def build_catalog(path: Path, tracks) -> Path:
    statements = [
        "CREATE TABLE tracks (path TEXT, artist TEXT, album_artist TEXT, album TEXT, title TEXT, date TEXT, genre TEXT, "
        "track_number TEXT, disc_number TEXT)"
    ]
    for track in tracks:
        values = [f"/music/Lossless/{track.path}", track.artist, track.album_artist, track.album, track.title,
                  track.date, track.genre, track.track_number, track.disc_number]
        statements.append("INSERT INTO tracks VALUES (" + ", ".join("'" + value.replace("'", "''") + "'" for value in values) + ")")
    return build_database(path, statements)


@pytest.fixture
def run_files(tmp_path):
    """The sources of a run: the library database with faults, its blobs, the catalog, and the extra folders file."""
    sources = tmp_path / "sources"
    library = build_plex_library(sources / DATABASE_FILES["library"], faulty_rows)
    blobs = build_blobs(sources / DATABASE_FILES["blobs"], [3, 4, 5, 8, 77])
    music = tmp_path / "Lossless"
    build_catalog(music / "catalog.db", CATALOG)
    extra = tmp_path / "extra.yml"
    extra.write_text("lossless: []\nlossy: []\n")
    return SimpleNamespace(library=library, blobs=blobs, music=music, extra=extra, root=tmp_path)


def arguments(files, dry_run, locks="on"):
    return SimpleNamespace(
        dir=files.music, library="lossless", plex_library_db=files.library, plex_blobs_db=files.blobs,
        data_dir=files.root / "data", catalog_dir=files.root / "catalogs", extra_folders_file=files.extra,
        locks=locks, dry_run=dry_run, output_dir=files.music,
    )

################################################################################
### A fake test server
################################################################################

class FakeClient:
    """Answers the calls of the API check from the library database of the fake server."""

    def __init__(self, database: Path) -> None:
        self.database_file = database
        connection = plex_sql.open_read_only(database)
        try:
            self.snapshot = lc.read_snapshot_from_database(connection, 10, "lossless")
        finally:
            connection.close()
        # The row ids that the API check asked for, and the rows that the fake API leaves out of its answers.
        self.requested = []
        self.left_out = set()

    def read_batch_by_id(self, row_ids):
        self.requested.extend(row_ids)
        row_ids = [row_id for row_id in row_ids if row_id not in self.left_out]
        names = {ARTIST_TYPE: "artist", ALBUM_TYPE: "album", TRACK_TYPE: "track"}
        answers = []
        for row_id in row_ids:
            item = self.snapshot.items[row_id]
            answer = {
                "ratingKey": str(row_id), "type": names[item.item_type], "title": item.title, "titleSort": item.title_sort,
                "Genre": [{"tag": genre} for genre in item.genres],
                "Field": [{"name": lp.LOCK_NAMES[code], "locked": True} for code in lp.parse_locks(item.user_fields)],
            }
            if item.parent_id:
                answer["parentRatingKey"] = str(item.parent_id)
            for key, value in (("index", item.index), ("parentIndex", item.disc), ("year", item.year)):
                if value is not None:
                    answer[key] = value
            if item.date:
                answer["originallyAvailableAt"] = item.date
            if item.track_artist:
                answer["originalTitle"] = item.track_artist
            if item.path:
                answer["Media"] = [{"Part": [{"file": f"{LOSSLESS_FOLDER}/{item.path}"}]}]
            answers.append(answer)
        return answers

    def get_container(self, path, params=None, timeout=None):
        found = [{"ratingKey": str(item.row_id)} for item in self.snapshot.of_type(ALBUM_TYPE) if params["query"] in item.title]
        return {"Hub": [{"type": "album", "Metadata": found}]}

    def count_items(self, section, item_type):
        return len(self.snapshot.of_type(item_type))


class FakeTestServer:
    """The parts of ScratchServer that a run uses, on a folder, with the same numbered steps."""

    def __init__(self, root: Path) -> None:
        self.server_dir = root
        self.database_dir = root / "config" / "Databases"
        self.database_dir.mkdir(parents=True)
        self.client = None
        self.events = []
        # What Plex changes by itself when it starts: statements run on the library database at each start.
        self.upkeep = []
        # Rows that the fake API leaves out, and the client of the last start (the run drops its own at the stop).
        self.left_out = set()
        self.last_client = None

    def stop(self, require_clean=True):
        with step_bar("Stopping the test server"):
            self.stop_container(require_clean)

    def stop_container(self, require_clean=True, progress=None):
        self.events.append("stop")
        self.client = None
        return True

    def load_databases(self, sources):
        for label, source in sources.items():
            copy_file(source, self.database_dir / DATABASE_FILES[label], description=f"Loading {DATABASE_FILES[label]}")

    def folder_is_clean(self):
        return sorted(path.name for path in self.database_dir.iterdir()) == sorted(DATABASE_FILES.values())

    def leftover_names(self):
        return sorted(set(path.name for path in self.database_dir.iterdir()) - set(DATABASE_FILES.values()))

    def start_and_wait(self):
        with step_bar("Starting the test server"):
            self.start_container()

    def start_container(self, progress=None):
        self.events.append("start")
        library = self.database_dir / DATABASE_FILES["library"]
        if self.upkeep:
            connection = sqlite3.connect(library)
            for statement in self.upkeep:
                connection.execute(statement)
            connection.commit()
            connection.close()
        self.client = FakeClient(library)
        self.client.left_out = self.left_out
        self.last_client = self.client


def run_with_standard_sqlite(runner, database, statements, transaction=True, seconds=0, read_only=False):
    """Run the statements of a repair with a standard SQLite in place of Plex SQLite (the path of the plan and of the
    library are paths of the throwaway container, which are turned back into paths of the test folder)."""
    text = ";\n".join(
        statement.replace(plex_sqlite.MOUNT_POINT, str(runner.server_dir)) for statement in statements
        if statement != "REINDEX icu_root"
    )
    connection = sqlite3.connect(database, isolation_level=None)
    try:
        connection.executescript(("BEGIN IMMEDIATE;\n" if transaction else "") + text + (";\nCOMMIT;" if transaction else ";"))
    finally:
        connection.close()
    return []


@pytest.fixture
def fake_test_server(tmp_path, monkeypatch):
    server = FakeTestServer(tmp_path / "plex-test")
    monkeypatch.setattr(
        plex_sqlite, "find_runner", lambda server_dir: plex_sqlite.SqliteRunner(server_dir, str(server_dir), "image", "1026:100")
    )
    monkeypatch.setattr(plex_sqlite, "run_statements", run_with_standard_sqlite)
    monkeypatch.setattr(plex_sqlite, "check_library_database", lambda runner, database: [])
    monkeypatch.setattr(plex_sqlite, "check_blobs_database", lambda runner, database: [])
    return server

################################################################################
### Whole runs
################################################################################

def test_a_dry_run_plans_the_repair_shows_every_step_and_changes_nothing(run_files):
    before = run_files.library.read_bytes()
    args = arguments(run_files, dry_run=True)
    helper.start_steps(rl.count_steps(True))
    run = rl.make_run(args, None)
    rl.run_dry(run, args)
    assert helper.steps_shown() == rl.DRY_RUN_STEPS
    assert run_files.library.read_bytes() == before
    rows = {change.item_type: change for change in run.report}
    assert rows["new_album"].count == 1 and rows["new_album"].status == "planned"
    assert rows["delete_row"].count == 1
    assert rows["delete_views"].count == 1
    assert not (run_files.music / DATABASE_FILES["library"]).exists()


def test_a_live_run_repairs_the_library_checks_it_and_writes_the_finished_databases(run_files, fake_test_server):
    args = arguments(run_files, dry_run=False)
    helper.start_steps(rl.count_steps(False))
    run = rl.make_run(args, fake_test_server)
    rl.run_live(run, args)
    assert helper.steps_shown() == rl.LIVE_RUN_STEPS
    statuses = {change.item_type: change.status for change in run.report}
    checks = {name: status for name, status in statuses.items() if name.startswith("check_")}
    assert set(checks) == {
        "check_api", "check_library_file", "check_blobs_file", "check_catalog", "check_formulas", "check_second_plan",
        "check_leftovers", "check_other_sections", "check_api_items", "check_repair_scope",
    }
    assert set(checks.values()) == {"passed"}
    assert statuses["new_album"] == "applied"
    finished = run_files.music / DATABASE_FILES["library"]
    assert finished.read_bytes() == (fake_test_server.database_dir / DATABASE_FILES["library"]).read_bytes()
    connection = plex_sql.open_read_only(finished)
    try:
        snapshot = lc.read_snapshot_from_database(connection, 10, "lossless")
    finally:
        connection.close()
    findings = lc.Findings()
    lc.compare_library(snapshot, lc.build_expected("lossless", sorted(CATALOG, key=lambda t: t.path)), findings)
    assert findings.by_kind == {}
    assert fake_test_server.events == ["stop", "start", "stop"]
    assert unchecked_files(run_files.music) == []
    # The API check read every row of the plan, once.
    assert sorted(fake_test_server.last_client.requested) == sorted(run.plan.rows)


def test_a_row_that_the_api_does_not_serve_fails_the_api_check(run_files, fake_test_server):
    fake_test_server.left_out = {5}
    args = arguments(run_files, dry_run=False)
    helper.start_steps(rl.count_steps(False))
    run = rl.make_run(args, fake_test_server)
    with pytest.raises(ValueError, match="check_api"):
        rl.run_live(run, args)
    failed = {change.item_type: change.message for change in run.report if change.status == "failed"}
    assert "1 row(s) are not served by the API" in failed["check_api"]
    assert unchecked_files(run_files.music) == []


def unchecked_files(folder):
    return sorted(path.name for path in folder.iterdir() if rl.UNCHECKED_SUFFIX in path.name)


def test_the_finished_databases_hold_nothing_that_the_test_server_does_by_itself(run_files, fake_test_server):
    fake_test_server.upkeep = [
        "UPDATE metadata_items SET updated_at = 99, extra_data = 'count 3' WHERE id = 900",
        "UPDATE library_sections SET user_fields = 'pv:x=1' WHERE id = 10",
    ]
    args = arguments(run_files, dry_run=False)
    helper.start_steps(rl.count_steps(False))
    run = rl.make_run(args, fake_test_server)
    rl.run_live(run, args)
    statuses = {change.item_type: change.status for change in run.report}
    assert statuses["check_other_sections"] == "passed" and statuses["check_api"] == "passed"
    finished = run_files.music / DATABASE_FILES["library"]
    assert rl.compare_fingerprints(rl.read_fingerprint_of_file(run_files.library, 10), rl.read_fingerprint_of_file(finished, 10)) == []
    server_file = fake_test_server.database_dir / DATABASE_FILES["library"]
    assert rl.compare_fingerprints(rl.read_fingerprint_of_file(finished, 10), rl.read_fingerprint_of_file(server_file, 10)) == [
        "section 10 settings changed", "section 3 items changed",
    ]


def test_a_failed_api_check_deletes_the_written_databases(run_files, fake_test_server, monkeypatch):
    monkeypatch.setattr(rl, "compare_api_items", lambda api_items, snapshot: ["row 5 title: API 'x', database 'y'"])
    args = arguments(run_files, dry_run=False)
    helper.start_steps(rl.count_steps(False))
    run = rl.make_run(args, fake_test_server)
    with pytest.raises(ValueError, match="check_api_items"):
        rl.run_live(run, args)
    assert not (run_files.music / DATABASE_FILES["library"]).exists()
    assert not (run_files.music / DATABASE_FILES["blobs"]).exists()
    assert unchecked_files(run_files.music) == []
    assert fake_test_server.events == ["stop", "start", "stop"]


def test_a_second_live_run_on_the_finished_databases_changes_nothing(run_files, fake_test_server, tmp_path):
    args = arguments(run_files, dry_run=False)
    helper.start_steps(rl.count_steps(False))
    rl.run_live(rl.make_run(args, fake_test_server), args)
    for label in ("library", "blobs"):
        shutil.copy(run_files.music / DATABASE_FILES[label], tmp_path / DATABASE_FILES[label])
    args.plex_library_db, args.plex_blobs_db = tmp_path / DATABASE_FILES["library"], tmp_path / DATABASE_FILES["blobs"]
    helper.start_steps(rl.count_steps(False))
    second = rl.make_run(args, fake_test_server)
    rl.run_live(second, args)
    changed = [change for change in second.report if change.status == "applied" and change.count and change.item_type != "finished_databases"]
    assert changed == []


def test_a_check_that_fails_stops_the_run_before_the_finished_databases_are_written(run_files, fake_test_server, monkeypatch):
    monkeypatch.setattr(plex_sqlite, "check_library_database", lambda runner, database: ["row 5 missing from index x"])
    args = arguments(run_files, dry_run=False)
    helper.start_steps(rl.count_steps(False))
    run = rl.make_run(args, fake_test_server)
    with pytest.raises(ValueError, match="check_library_file"):
        rl.run_live(run, args)
    assert not (run_files.music / DATABASE_FILES["library"]).exists()
    assert unchecked_files(run_files.music) == []
    assert fake_test_server.events == ["stop"]

################################################################################
### Parts
################################################################################

def test_the_fingerprint_sees_any_change_of_another_section_and_of_any_setting(tmp_path):
    library = build_plex_library(tmp_path / "library.db", faulty_rows)
    before = rl.read_fingerprint_of_file(library, 10)
    edit = sqlite3.connect(library)
    edit.execute("UPDATE metadata_items SET title = 'Other' WHERE id = 900")
    edit.execute("UPDATE library_sections SET agent = 'x', scanned_at = 5 WHERE id = 10")
    edit.execute("UPDATE metadata_items SET title = 'Changed' WHERE id = 3")
    edit.commit()
    edit.close()
    assert rl.compare_fingerprints(before, rl.read_fingerprint_of_file(library, 10)) == [
        "section 10 settings changed", "section 3 items changed",
    ]


def test_the_fingerprint_sees_the_values_that_plex_keeps_for_itself_but_not_the_section_times(tmp_path):
    library = build_plex_library(tmp_path / "library.db", faulty_rows)
    before = rl.read_fingerprint_of_file(library, 10)
    edit = sqlite3.connect(library)
    edit.execute("UPDATE library_sections SET scanned_at = 77 WHERE id = 3")
    edit.commit()
    assert rl.compare_fingerprints(before, rl.read_fingerprint_of_file(library, 10)) == []
    edit.execute("UPDATE library_sections SET user_fields = 'pv:lastBlurHashChangedAt=9' WHERE id = 10")
    edit.execute("UPDATE metadata_items SET updated_at = 99 WHERE id = 900")
    edit.commit()
    edit.close()
    assert rl.compare_fingerprints(before, rl.read_fingerprint_of_file(library, 10)) == [
        "section 10 settings changed", "section 3 items changed",
    ]


def test_a_repair_that_writes_outside_its_section_fails_the_scope_check(run_files, fake_test_server, monkeypatch):
    def repair_and_touch_the_show(runner, database, statements, transaction=True, seconds=0, read_only=False):
        result = run_with_standard_sqlite(runner, database, statements, transaction, seconds, read_only)
        if any("metadata_items" in statement for statement in statements):
            run_with_standard_sqlite(runner, database, ["UPDATE metadata_items SET updated_at = 7 WHERE id = 900"])
        return result

    monkeypatch.setattr(plex_sqlite, "run_statements", repair_and_touch_the_show)
    args = arguments(run_files, dry_run=False)
    helper.start_steps(rl.count_steps(False))
    run = rl.make_run(args, fake_test_server)
    with pytest.raises(ValueError, match="check_repair_scope"):
        rl.run_live(run, args)


class FakeScanClient:
    """Gives the track count of a scan that adds tracks over time."""

    def __init__(self, counts):
        self.counts = list(counts)

    def read_count_from_database(self, query, parameters):
        return [(self.counts.pop(0) if len(self.counts) > 1 else self.counts[0],)]


def fake_time(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(rl, "clock", lambda: now[0])
    monkeypatch.setattr(rl, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    return now


def test_the_scan_waits_for_the_tracks_that_arrive_after_the_scan_flag_is_off(monkeypatch):
    fake_time(monkeypatch)
    client = FakeScanClient([100, 105, 105, 110])
    rl.wait_for_tracks(client, 10, 110, lambda n: None)
    assert client.counts == [110]


def test_the_wait_for_the_tracks_ends_when_no_track_arrives_for_a_while(monkeypatch):
    now = fake_time(monkeypatch)
    rl.wait_for_tracks(FakeScanClient([100, 108]), 10, 110, lambda n: None)
    assert rl.SCAN_STALL_SECONDS <= now[0] < rl.SCAN_STALL_SECONDS + 2 * rl.SCAN_POLL_SECONDS


def test_the_scan_reads_the_folder_of_each_missing_track_once_and_not_the_tracks_of_an_added_folder(run_files):
    run = rl.make_run(arguments(run_files, dry_run=True), None)
    paths = [f"{F1990}/01 - c.flac", f"{F1990}/02 - d.flac", "Rock/Rock/.Hidden/[2001] Y/01 - y.flac"]
    added = [f"{LOSSLESS_FOLDER}/Rock/Rock/.Hidden"]
    assert rl.folders_to_scan(run, paths, added) == [f"{LOSSLESS_FOLDER}/{F1990}"]


def test_a_difference_between_the_api_and_the_database_is_a_problem():
    row = lc.PlexItem(3, TRACK_TYPE, 2, "a", "a", index=1, user_fields="lockedFields=1")
    snapshot = lc.Snapshot(10, {3: row})
    same = lc.PlexItem(3, TRACK_TYPE, 2, "a", "a", index=1, locked={"title"})
    assert rl.compare_api_items({3: same}, snapshot) == []
    other = lc.PlexItem(3, TRACK_TYPE, 2, "b", "a", index=1, locked=set())
    problems = rl.compare_api_items({3: other}, snapshot)
    assert any("title" in problem for problem in problems)
    assert any("locks" in problem for problem in problems)


def test_a_copy_is_read_back_and_compared_with_its_source(tmp_path):
    source = tmp_path / "source.db"
    source.write_bytes(b"x" * 100000)
    helper.start_steps(1)
    rl.copy_and_hash(source, tmp_path / "out" / "copy.db", "Writing copy.db")
    assert (tmp_path / "out" / "copy.db").read_bytes() == source.read_bytes()
    assert not (tmp_path / "out" / "copy.db.part").exists()


def test_the_report_file_counts_as_missing_only_the_plex_files_that_the_catalog_lacks():
    findings = lc.Findings()
    findings.add("missing_track", "track", "A/new.flac", "not in Plex", "in the catalog")
    findings.add("missing_track", "track", "A/stray.flac", "in Plex", "not in the catalog")
    findings.add("skipped_track", "track", "B/bad.flac", "no ALBUM tag", "not changed")
    findings.add("duplicate_track", "track", "C/twice.flac", "row 7", "deleted")
    run = SimpleNamespace(
        plan=SimpleNamespace(findings=findings), summary={}, status=lambda: "planned",
        report=[
            Change("scan_track", 1, "api", "planned", "A/new.flac:  -> "),
            Change("add_folder", 1, "api", "planned", "/music/.dot"),
            Change("missing_track", 2, "", "skipped", "both"),
            Change("skipped_track", 1, "", "skipped", "B/bad.flac: no ALBUM tag -> not changed"),
            Change("duplicate_track", 1, "", "skipped", "C/twice.flac: row 7 -> deleted"),
        ],
    )
    rows = {change.item_type: change for change in rl.summary_report(run)}
    # A catalog track that Plex lacks is counted by scan_track only: the run scans it.
    assert (rows["missing_track"].count, rows["scan_track"].count) == (1, 1)
    assert rows["skipped_track"].count == rows["duplicate_track"].count == 1
