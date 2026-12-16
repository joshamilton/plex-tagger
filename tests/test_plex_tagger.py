################################################################################
### test_plex_tagger.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_tagger.py: the arguments, the exit codes, the run loop, and
### the token. Folders are temporary, the server is a local stub, and the token
### is fake.
################################################################################

import csv
import sys
from pathlib import Path

import pytest

import plex_tagger
from plex_changes import Change

from conftest import FAKE_SERVER_ID, FAKE_TOKEN


def read_report(tree) -> list[dict]:
    with (tree["output"] / "plex_tagger_changes.csv").open(newline="") as handle:
        return list(csv.DictReader(handle))


def make_changes(count=0, status="planned"):
    """Rows of the report, as find_changes makes them."""
    return [Change(f"row_{i}", 1, "api", status) for i in range(count)]


class FakeRebuild:
    """Stands in for the functions of rebuild_library: find_changes, apply_changes, and check_finished.

    Attributes:
        changes: The number of rows that find_changes makes
        outcome: What apply_changes returns
        found: The number of times that find_changes ran
        applied: The number of times that apply_changes ran
    """

    def __init__(self, changes=0, outcome=True):
        self.changes = changes
        self.outcome = outcome
        self.found = 0
        self.applied = 0
        self.finished = []

    def find_changes(self, context):
        self.found += 1
        return make_changes(self.changes)

    def apply_changes(self, context, changes):
        self.applied += 1
        for change in changes:
            change.status = "applied"
        return self.outcome

    def check_finished(self, context, finished_dir):
        self.finished.append(sorted(path.name for path in finished_dir.iterdir()))
        return []


def use_rebuild(monkeypatch, **options) -> FakeRebuild:
    """Replace the functions of rebuild_library that the run calls."""
    fake = FakeRebuild(**options)
    for name in ("find_changes", "apply_changes", "check_finished"):
        monkeypatch.setattr(plex_tagger.rebuild_library, name, getattr(fake, name))
    return fake


@pytest.fixture(autouse=True)
def use_a_simple_rebuild(monkeypatch):
    """Run these tests with a rebuild that has no changes, so that they test the utility and not the rebuild.

    A test that needs other rows sets them itself.
    """
    return use_rebuild(monkeypatch)

################################################################################
### Arguments
################################################################################

LIBRARY_OPTIONS = ["--dir", "/music/Lossless", "--library", "lossless"]


def test_defaults(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["plex_tagger.py", "--dry-run"] + LIBRARY_OPTIONS)
    args = plex_tagger.parse_arguments()
    assert str(args.plex_library_db).endswith("Plug-in Support/Databases/com.plexapp.plugins.library.db")
    assert str(args.plex_blobs_db).endswith("Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db")
    assert str(args.data_dir) == "data/plex_db"
    assert str(args.catalog_dir) == "data/catalogs"
    assert args.library == "lossless"
    assert str(args.test_server_dir) == "/Volumes/docker/plex-test"
    assert args.dry_run is True
    assert str(args.extra_folders_file) == "config/extra-library-folders.yml"
    assert args.log_level == "INFO"


def test_dir_sets_the_output_folder_and_the_log_file(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["plex_tagger.py", "--dry-run", "--dir", "/music/Lossy", "--library", "lossy"])
    args = plex_tagger.parse_arguments()
    assert str(args.dir) == "/music/Lossy"
    assert str(args.output_dir) == "/music/Lossy"
    assert str(args.log_file) == "/music/Lossy/plex_tagger.log"


def test_the_output_folder_and_the_log_file_can_be_set_apart_from_dir(monkeypatch):
    monkeypatch.setattr(
        sys, "argv", ["plex_tagger.py", "--dry-run"] + LIBRARY_OPTIONS + ["--output-dir", "out", "--log-file", "x.log"]
    )
    args = plex_tagger.parse_arguments()
    assert (str(args.output_dir), str(args.log_file)) == ("out", "x.log")


def test_the_options_of_the_two_catalogs_are_gone(monkeypatch):
    for option in ("--lossless-catalog", "--lossy-catalog"):
        monkeypatch.setattr(sys, "argv", ["plex_tagger.py", "--dry-run"] + LIBRARY_OPTIONS + [option, "x.db"])
        with pytest.raises(SystemExit) as error:
            plex_tagger.parse_arguments()
        assert error.value.code == 2


def test_changes_are_applied_by_default(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["plex_tagger.py"] + LIBRARY_OPTIONS)
    assert plex_tagger.parse_arguments().dry_run is False


@pytest.mark.parametrize("library", ["classical", "both"])
def test_a_wrong_library_is_a_usage_error(run_main, base_arguments, library):
    assert run_main(base_arguments + ["--dry-run", "--library", library]) == 2


@pytest.mark.parametrize("option", ["--dir", "--library"])
def test_dir_and_library_are_required(run_main, option):
    arguments = ["--dry-run"] + LIBRARY_OPTIONS
    del arguments[arguments.index(option):arguments.index(option) + 2]
    assert run_main(arguments) == 2


def test_help_exits_with_0(run_main, capsys):
    assert run_main(["--help"]) == 0
    assert "--dry-run" in capsys.readouterr().out

################################################################################
### Exit codes
################################################################################

def test_an_applying_run_without_the_test_server_folder_exits_3_and_copies_nothing(
    run_main, base_arguments, source_tree, tmp_path
):
    assert run_main(base_arguments + ["--test-server-dir", str(tmp_path / "not-mounted")]) == 3
    assert "not-mounted" in source_tree["log"].read_text()
    assert not source_tree["data"].exists()
    assert not source_tree["catalog"].exists()


def test_an_applying_run_without_a_token_in_the_preferences_exits_4_and_copies_nothing(
    run_main, base_arguments, source_tree, server_folder
):
    server_folder.preferences.write_text('<Preferences ProcessedMachineIdentifier="x" />')
    assert run_main(base_arguments + ["--test-server-dir", str(server_folder.dir)]) == 4
    assert not source_tree["data"].exists()


def test_a_dry_run_needs_no_test_server_folder(run_main, base_arguments, source_tree, tmp_path):
    assert run_main(base_arguments + ["--dry-run", "--test-server-dir", str(tmp_path / "not-mounted")]) == 0
    assert read_report(source_tree) == []


@pytest.mark.parametrize("option", ["--plex-library-db", "--plex-blobs-db"])
def test_a_missing_source_file_exits_3_and_names_it(run_main, base_arguments, source_tree, option):
    arguments = base_arguments + ["--dry-run", option, str(source_tree["source"] / "nonexistent.db")]
    assert run_main(arguments) == 3
    assert "nonexistent.db" in source_tree["log"].read_text()


def test_a_folder_without_a_catalog_exits_3_and_names_the_catalog(run_main, base_arguments, source_tree, tmp_path):
    assert run_main(base_arguments + ["--dry-run", "--dir", str(tmp_path / "empty")]) == 3
    assert "catalog.db" in source_tree["log"].read_text()
    assert not source_tree["data"].exists()


def test_a_cut_off_copy_exits_4_and_is_deleted(run_main, base_arguments, source_tree):
    path = source_tree["source"] / "com.plexapp.plugins.library.blobs.db"
    from conftest import build_database
    build_database(path, ["CREATE TABLE blobs (x)"], rows=2000)
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])
    assert run_main(base_arguments + ["--dry-run"]) == 4
    assert not (source_tree["data"] / "com.plexapp.plugins.library.blobs.db").exists()


def test_a_library_without_a_section_exits_4(run_main, base_arguments, source_tree, make_library_database):
    make_library_database(source_tree["source"] / "com.plexapp.plugins.library.db", sections=[])
    assert run_main(base_arguments + ["--dry-run"]) == 4


def test_an_unexpected_error_exits_1(run_main, base_arguments, monkeypatch):
    def broken(context, report_path):
        raise KeyError("something unexpected")

    monkeypatch.setattr(plex_tagger, "run_rebuild", broken)
    assert run_main(base_arguments + ["--dry-run"]) == 1

################################################################################
### Dry run and copies
################################################################################

def test_a_dry_run_copies_the_databases_writes_the_report_and_the_log(run_main, base_arguments, source_tree):
    assert run_main(base_arguments + ["--dry-run"]) == 0
    assert (source_tree["data"] / "com.plexapp.plugins.library.db").exists()
    assert (source_tree["data"] / "com.plexapp.plugins.library.blobs.db").exists()
    assert (source_tree["catalog"] / "catalog.db").exists()
    assert (source_tree["output"] / "plex_tagger_changes.csv").read_text().startswith("item_type,count,method,status,message")
    log = source_tree["log"].read_text()
    assert "0 row(s) of the report are planned" in log
    assert "Run completed successfully" in log


def test_a_second_run_copies_every_file_again(run_main, base_arguments, source_tree, make_catalog_database):
    assert run_main(base_arguments + ["--dry-run"]) == 0
    make_catalog_database(source_tree["dir"] / "catalog.db", tracks=9)
    assert run_main(base_arguments + ["--dry-run"]) == 0
    import sqlite3
    connection = sqlite3.connect(source_tree["catalog"] / "catalog.db")
    assert connection.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 9
    connection.close()
    # Each copy writes one line with its two paths (and a line of its numbered step).
    assert sum(" -> " in line for line in source_tree["log"].read_text().splitlines()) == 3


def test_the_library_option_limits_the_run_to_one_library(run_main, base_arguments, source_tree):
    arguments = base_arguments + ["--dry-run", "--library", "lossy", "--dir", str(source_tree["lossy_dir"])]
    assert run_main(arguments) == 0
    log = source_tree["log"].read_text()
    assert "The lossy library is Plex section 8" in log
    assert "The lossless library" not in log


def test_the_report_the_log_and_the_copies_follow_dir_when_no_other_folder_is_given(run_main, source_tree):
    folder = source_tree["lossy_dir"]
    arguments = [
        "--plex-library-db", str(source_tree["source"] / "com.plexapp.plugins.library.db"),
        "--plex-blobs-db", str(source_tree["source"] / "com.plexapp.plugins.library.blobs.db"),
        "--dir", str(folder), "--library", "lossy", "--data-dir", str(source_tree["data"]),
        "--catalog-dir", str(source_tree["catalog"]), "--dry-run",
    ]
    assert run_main(arguments) == 0
    # The folder holds the catalog, the report, and the log, and nothing else.
    assert sorted(path.name for path in folder.iterdir()) == ["catalog.db", "plex_tagger.log", "plex_tagger_changes.csv"]

################################################################################
### test server
################################################################################

def test_an_applying_run_stops_loads_starts_stops_and_writes_the_finished_databases(
    run_main, base_arguments, source_tree, scratch_setup
):
    assert run_main(base_arguments + scratch_setup.arguments) == 0
    assert scratch_setup.docker.verbs() == ["stop", "start", "context", "port", "exec", "inspect", "stop"]
    assert "Identity check passed" in source_tree["log"].read_text()
    assert read_report(source_tree) == []
    # The finished databases are in the output folder itself, beside the report, with no subfolder.
    assert sorted(path.name for path in source_tree["output"].iterdir()) == [
        "com.plexapp.plugins.library.blobs.db", "com.plexapp.plugins.library.db", "plex_tagger_changes.csv",
    ]
    # The test server holds the working copies that the run made.
    for name in ("com.plexapp.plugins.library.db", "com.plexapp.plugins.library.blobs.db"):
        assert (scratch_setup.database_dir / name).read_bytes() == (source_tree["data"] / name).read_bytes()


def test_the_docker_commands_all_name_the_test_container(run_main, base_arguments, scratch_setup):
    assert run_main(base_arguments + scratch_setup.arguments) == 0
    for command in scratch_setup.docker.commands:
        assert command[0] in ("stop", "start", "port", "context", "exec", "inspect")
        if command[0] != "context":
            assert "plex-test" in command


def test_a_dry_run_starts_no_server(run_main, base_arguments, scratch_setup):
    assert run_main(base_arguments + scratch_setup.arguments + ["--dry-run"]) == 0
    assert scratch_setup.docker.commands == []
    assert scratch_setup.server.requests == []
    assert not (Path(scratch_setup.dir) / "finished").exists()


def test_a_wrong_server_exits_1_stops_the_server_and_writes_no_finished_databases(
    run_main, base_arguments, source_tree, scratch_setup, fake_server
):
    fake_server.machine_identifier = "production-id"
    assert run_main(base_arguments + scratch_setup.arguments) == 1
    log = source_tree["log"].read_text()
    assert "production-id" in log and FAKE_SERVER_ID in log
    assert FAKE_TOKEN not in log
    assert all("X-Plex-Token" not in headers for _, _, headers in fake_server.requests)
    assert [path for _, path, _ in fake_server.requests] == ["/identity", "/identity"]
    assert scratch_setup.docker.verbs()[-1] == "stop"
    assert not (source_tree["output"] / "com.plexapp.plugins.library.db").exists()


def test_a_server_that_does_not_answer_exits_1_and_is_stopped(run_main, base_arguments, source_tree, scratch_setup, fake_server):
    fake_server.unavailable_answers = 10**6
    assert run_main(base_arguments + scratch_setup.arguments) == 1
    assert scratch_setup.docker.verbs()[-1] == "stop"
    assert not (source_tree["output"] / "com.plexapp.plugins.library.db").exists()


def test_a_wrong_server_stops_the_run_before_the_rebuild(run_main, base_arguments, scratch_setup, fake_server, monkeypatch):
    fake = use_rebuild(monkeypatch, changes=2)
    fake_server.machine_identifier = "production-id"
    assert run_main(base_arguments + scratch_setup.arguments) == 1
    assert fake.found == 0 and fake.applied == 0


def test_the_production_port_stops_the_run_before_any_request_and_the_server_is_stopped(
    run_main, base_arguments, source_tree, scratch_setup
):
    scratch_setup.docker.port = 32400
    assert run_main(base_arguments + scratch_setup.arguments) == 1
    assert scratch_setup.server.requests == []
    assert scratch_setup.docker.verbs()[-1] == "stop"


def test_files_that_a_killed_server_left_do_not_stop_the_next_run_and_are_removed_by_the_copy(
    run_main, base_arguments, source_tree, scratch_setup
):
    for suffix in ("-wal", "-shm"):
        (scratch_setup.database_dir / ("com.plexapp.plugins.library.db" + suffix)).write_bytes(b"leftover")
    run_main(base_arguments + scratch_setup.arguments)
    assert scratch_setup.docker.verbs()[:2] == ["stop", "start"]
    assert (scratch_setup.database_dir / "com.plexapp.plugins.library.db").read_bytes() == (
        source_tree["data"] / "com.plexapp.plugins.library.db"
    ).read_bytes()
    assert not (scratch_setup.database_dir / "com.plexapp.plugins.library.db-shm").exists()
    assert "databases are not complete" in source_tree["log"].read_text()


def test_old_finished_databases_are_removed_at_the_start_of_an_applying_run(
    run_main, base_arguments, source_tree, scratch_setup
):
    finished = source_tree["output"]
    finished.mkdir(parents=True)
    (finished / "com.plexapp.plugins.library.db").write_bytes(b"old")
    scratch_setup.docker.leave_wal_after_stop = True
    assert run_main(base_arguments + scratch_setup.arguments) == 1
    assert not (finished / "com.plexapp.plugins.library.db").exists()


def test_an_applying_run_in_the_library_folder_removes_no_other_file(run_main, source_tree, scratch_setup):
    folder = source_tree["dir"]
    music = folder / "Artist" / "Album"
    music.mkdir(parents=True)
    (music / "01.flac").write_bytes(b"music")
    (folder / "standardize.log").write_text("log of music-tagger")
    (folder / "com.plexapp.plugins.library.db").write_bytes(b"old")
    (folder / "com.plexapp.plugins.library.db-wal").write_bytes(b"old")
    arguments = [
        "--plex-library-db", str(source_tree["source"] / "com.plexapp.plugins.library.db"),
        "--plex-blobs-db", str(source_tree["source"] / "com.plexapp.plugins.library.blobs.db"),
        "--dir", str(folder), "--library", "lossless", "--data-dir", str(source_tree["data"]),
        "--catalog-dir", str(source_tree["catalog"]),
    ] + scratch_setup.arguments
    assert run_main(arguments) == 0
    assert (music / "01.flac").read_bytes() == b"music"
    assert (folder / "standardize.log").read_text() == "log of music-tagger"
    assert (folder / "catalog.db").exists()
    names = sorted(path.name for path in folder.iterdir())
    assert names == [
        "Artist", "catalog.db", "com.plexapp.plugins.library.blobs.db", "com.plexapp.plugins.library.db",
        "plex_tagger.log", "plex_tagger_changes.csv", "standardize.log",
    ]
    # The new finished database replaced the old one, and the old -wal file is gone.
    assert (folder / "com.plexapp.plugins.library.db").read_bytes() != b"old"

################################################################################
### The rebuild
################################################################################

def test_a_dry_run_writes_the_changes_as_planned_and_applies_nothing(run_main, base_arguments, source_tree, monkeypatch):
    fake = use_rebuild(monkeypatch, changes=2)
    assert run_main(base_arguments + ["--dry-run"]) == 0
    assert [row["status"] for row in read_report(source_tree)] == ["planned", "planned"]
    assert fake.found == 1 and fake.applied == 0


def test_changes_are_applied_and_the_report_holds_the_result(run_main, base_arguments, source_tree, scratch_setup, monkeypatch):
    fake = use_rebuild(monkeypatch, changes=3)
    assert run_main(base_arguments + scratch_setup.arguments) == 0
    assert fake.applied == 1
    assert [row["status"] for row in read_report(source_tree)] == ["applied"] * 3


def test_a_rebuild_that_fails_stops_the_run_and_the_report_is_written(
    run_main, base_arguments, source_tree, scratch_setup, monkeypatch
):
    fake = use_rebuild(monkeypatch, changes=2, outcome=False)
    assert run_main(base_arguments + scratch_setup.arguments) == 1
    assert len(read_report(source_tree)) == 2
    # The server is stopped, no finished databases are written, and they are not checked.
    assert scratch_setup.docker.verbs()[-1] == "stop"
    assert not (source_tree["output"] / "com.plexapp.plugins.library.db").exists()
    assert fake.finished == []


def test_an_error_in_the_rebuild_stops_the_run_and_the_report_is_still_written(
    run_main, base_arguments, source_tree, scratch_setup, monkeypatch
):
    use_rebuild(monkeypatch, changes=2)

    def broken(context, changes):
        context.report.append(Change("rescan_track", 1, "api", "failed", "the scan stopped"))
        raise RuntimeError("the scan stopped")

    monkeypatch.setattr(plex_tagger.rebuild_library, "apply_changes", broken)
    assert run_main(base_arguments + scratch_setup.arguments) == 1
    assert [row["status"] for row in read_report(source_tree)] == ["planned", "planned", "failed"]
    assert scratch_setup.docker.verbs()[-1] == "stop"
    assert not (source_tree["output"] / "com.plexapp.plugins.library.db").exists()


def test_the_check_of_the_finished_databases_sets_its_row_and_can_fail_the_run(
    run_main, base_arguments, source_tree, scratch_setup, monkeypatch
):
    fake = use_rebuild(monkeypatch)
    seen = []

    def check_finished(context, finished_dir):
        seen.append(sorted(path.name for path in finished_dir.iterdir()))
        row = Change("check_finished", 1, "sql", "failed", "bad")
        context.report.append(row)
        return [row]

    monkeypatch.setattr(plex_tagger.rebuild_library, "check_finished", check_finished)
    assert run_main(base_arguments + scratch_setup.arguments) == 1
    assert seen == [["com.plexapp.plugins.library.blobs.db", "com.plexapp.plugins.library.db", "plex_tagger_changes.csv"]]
    assert [row["status"] for row in read_report(source_tree)] == ["failed"]


def test_a_run_with_a_test_set_writes_no_finished_databases_and_skips_the_check(
    run_main, base_arguments, source_tree, scratch_setup, monkeypatch, tmp_path
):
    monkeypatch.setattr(plex_tagger.rebuild_library, "check_finished", lambda context, finished_dir: pytest.fail("the check must not run"))
    test_set = tmp_path / "set.yml"
    test_set.write_text("name: x\nlibrary: lossless\nfolders: []\n")
    assert run_main(base_arguments + scratch_setup.arguments + ["--test-set", str(test_set)]) == 0
    assert not (source_tree["output"] / "com.plexapp.plugins.library.db").exists()


def test_a_run_with_a_test_set_and_keep_test_library_writes_and_checks_the_finished_databases(
    run_main, base_arguments, source_tree, scratch_setup, monkeypatch, tmp_path
):
    fake = use_rebuild(monkeypatch)
    test_set = tmp_path / "set.yml"
    test_set.write_text("name: x\nlibrary: lossless\nfolders: []\n")
    assert run_main(base_arguments + scratch_setup.arguments + ["--test-set", str(test_set), "--keep-test-library"]) == 0
    assert sorted(path.name for path in source_tree["output"].iterdir()) == [
        "com.plexapp.plugins.library.blobs.db", "com.plexapp.plugins.library.db", "plex_tagger_changes.csv",
    ]
    assert fake.finished == [["com.plexapp.plugins.library.blobs.db", "com.plexapp.plugins.library.db", "plex_tagger_changes.csv"]]

################################################################################
### Token
################################################################################

def test_the_token_is_not_in_the_log_the_report_or_the_output(
    run_main, base_arguments, source_tree, scratch_setup, monkeypatch, capsys
):
    # The failing step puts the token in its error message, which is the worst case.
    use_rebuild(monkeypatch, changes=1)

    def broken(context, changes):
        raise RuntimeError(f"the server said no to {FAKE_TOKEN}")

    monkeypatch.setattr(plex_tagger.rebuild_library, "apply_changes", broken)
    assert run_main(base_arguments + scratch_setup.arguments + ["--log-level", "DEBUG"]) == 1
    output = capsys.readouterr()
    assert FAKE_TOKEN not in source_tree["log"].read_text()
    assert FAKE_TOKEN not in (source_tree["output"] / "plex_tagger_changes.csv").read_text()
    assert FAKE_TOKEN not in output.out
    assert FAKE_TOKEN not in output.err
    assert "[token removed]" in source_tree["log"].read_text()


def test_the_token_is_not_in_the_log_after_an_unexpected_error(run_main, base_arguments, source_tree, scratch_setup, monkeypatch, capsys):
    def broken(context, report_path):
        raise KeyError(f"unexpected {FAKE_TOKEN}")

    monkeypatch.setattr(plex_tagger, "run_rebuild", broken)
    assert run_main(base_arguments + scratch_setup.arguments) == 1
    output = capsys.readouterr()
    assert "Unexpected error" in source_tree["log"].read_text()
    assert FAKE_TOKEN not in source_tree["log"].read_text()
    assert FAKE_TOKEN not in output.err


def test_the_token_is_not_in_the_log_of_a_plain_run(run_main, base_arguments, source_tree, scratch_setup, capsys):
    assert run_main(base_arguments + scratch_setup.arguments + ["--log-level", "DEBUG"]) == 0
    assert FAKE_TOKEN not in source_tree["log"].read_text()
    assert FAKE_TOKEN not in capsys.readouterr().err


def test_locks_are_on_by_default_and_accept_on_and_off(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["plex_tagger.py", "--dry-run"] + LIBRARY_OPTIONS)
    assert plex_tagger.parse_arguments().locks == "on"
    monkeypatch.setattr(sys, "argv", ["plex_tagger.py", "--dry-run", "--locks", "off"] + LIBRARY_OPTIONS)
    assert plex_tagger.parse_arguments().locks == "off"


def test_a_wrong_value_of_locks_is_a_usage_error(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["plex_tagger.py", "--dry-run", "--locks", "some"] + LIBRARY_OPTIONS)
    with pytest.raises(SystemExit) as stop:
        plex_tagger.parse_arguments()
    assert stop.value.code == 2


def test_poll_seconds_is_30_by_default_and_accepts_any_positive_integer(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["plex_tagger.py", "--dry-run"] + LIBRARY_OPTIONS)
    assert plex_tagger.parse_arguments().poll_seconds == 30
    for value in ("1", "600", "86400"):
        monkeypatch.setattr(sys, "argv", ["plex_tagger.py", "--dry-run", "--poll-seconds", value] + LIBRARY_OPTIONS)
        assert plex_tagger.parse_arguments().poll_seconds == int(value)


def test_a_poll_seconds_that_is_not_a_positive_integer_is_a_usage_error(monkeypatch):
    for value in ("0", "-5", "ten", "1.5"):
        monkeypatch.setattr(sys, "argv", ["plex_tagger.py", "--dry-run", "--poll-seconds", value] + LIBRARY_OPTIONS)
        with pytest.raises(SystemExit) as stop:
            plex_tagger.parse_arguments()
        assert stop.value.code == 2


################################################################################
### The explanation of an error of the Plex database
################################################################################

class FakeCheckedServer:
    def __init__(self, lines, faults, fails=False):
        self.lines, self.faults, self.fails = lines, faults, fails

    def sqlite_error_lines(self):
        return self.lines

    def check_library_database(self):
        if self.fails:
            raise plex_tagger.PlexServerError("docker failed")
        return self.faults


def test_the_explanation_logs_the_lines_of_plex_and_the_faults_of_the_check_as_errors(caplog):
    server = FakeCheckedServer(["SQLITE3:0x208, 779, index corruption"], ["row 1452480 missing from index index_x"])
    with caplog.at_level("ERROR"):
        plex_tagger.explain_server_error(server)
    messages = [record.getMessage() for record in caplog.records]
    assert "Plex log: SQLITE3:0x208, 779, index corruption" in messages
    assert "Plex SQLite check: row 1452480 missing from index index_x" in messages
    assert all(record.levelname == "ERROR" for record in caplog.records)


def test_the_explanation_never_raises_when_the_check_fails(caplog):
    with caplog.at_level("ERROR"):
        plex_tagger.explain_server_error(FakeCheckedServer([], [], fails=True))
    assert "could not run: docker failed" in caplog.text


def test_a_run_that_stops_with_a_500_explains_the_error_before_it_stops_the_server(monkeypatch, tmp_path):
    order = []

    class Scratch:
        def stop(self, require_clean=True):
            order.append("stop")

        def load_databases(self, sources):
            raise plex_tagger.PlexServerError("PUT failed: 500", 500)

    monkeypatch.setattr(plex_tagger, "explain_server_error", lambda scratch: order.append("explain"))
    monkeypatch.setattr(plex_tagger, "remove_finished_databases", lambda folder: None)
    context = type("Context", (), {"paths": {"library": 1, "blobs": 2, "catalog": 3}})()
    with pytest.raises(plex_tagger.PlexServerError):
        plex_tagger.run_on_scratch_server(context, Scratch(), tmp_path / "r.csv", tmp_path)
    assert order == ["stop", "explain", "stop"]


def test_a_run_that_stops_with_another_status_does_not_run_the_check(monkeypatch, tmp_path):
    order = []

    class Scratch:
        def stop(self, require_clean=True):
            order.append("stop")

        def load_databases(self, sources):
            raise plex_tagger.PlexServerError("not found", 404)

    monkeypatch.setattr(plex_tagger, "explain_server_error", lambda scratch: order.append("explain"))
    monkeypatch.setattr(plex_tagger, "remove_finished_databases", lambda folder: None)
    context = type("Context", (), {"paths": {"library": 1, "blobs": 2, "catalog": 3}})()
    with pytest.raises(plex_tagger.PlexServerError):
        plex_tagger.run_on_scratch_server(context, Scratch(), tmp_path / "r.csv", tmp_path)
    assert order == ["stop", "stop"]
