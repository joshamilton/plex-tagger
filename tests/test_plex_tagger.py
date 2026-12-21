################################################################################
### test_plex_tagger.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_tagger.py: the arguments, the exit codes, the terminal
### output, the stop of the test server after an error, and the token. Folders
### are temporary, the server is a local stub, and the token is fake.
################################################################################

import csv
import sys
from pathlib import Path

import pytest

import plex_tagger
import repair_library
from plex_api import PlexServerError

from conftest import FAKE_TOKEN, build_plex_library
from test_repair_library import run_files  # noqa: F401 (a fixture)

################################################################################
### Arguments
################################################################################

LIBRARY_OPTIONS = ["--dir", "/music/Lossless", "--library", "lossless"]


def parse(monkeypatch, options):
    monkeypatch.setattr(sys, "argv", ["plex_tagger.py"] + options)
    return plex_tagger.parse_arguments()


def test_defaults(monkeypatch):
    args = parse(monkeypatch, ["--dry-run"] + LIBRARY_OPTIONS)
    assert str(args.plex_library_db).endswith("Plug-in Support/Databases/com.plexapp.plugins.library.db")
    assert str(args.plex_blobs_db).endswith("Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db")
    assert (str(args.data_dir), str(args.catalog_dir)) == ("data/plex_db", "data/catalogs")
    assert str(args.test_server_dir) == "/Volumes/docker/plex-test"
    assert str(args.extra_folders_file) == "config/extra-library-folders.yml"
    assert (args.dry_run, args.locks, args.log_level) == (True, "on", "INFO")


def test_dir_sets_the_output_folder_and_the_log_file(monkeypatch):
    args = parse(monkeypatch, ["--dir", "/music/Lossy", "--library", "lossy"])
    assert (str(args.output_dir), str(args.log_file)) == ("/music/Lossy", "/music/Lossy/plex_tagger.log")


@pytest.mark.parametrize("option", [["--test-set", "x.yml"], ["--keep-test-library"], ["--poll-seconds", "30"],
                                    ["--scan-rounds", "3"], ["--locks", "maybe"]])
def test_an_option_that_is_gone_or_a_wrong_value_is_a_usage_error(monkeypatch, option):
    with pytest.raises(SystemExit) as error:
        parse(monkeypatch, LIBRARY_OPTIONS + option)
    assert error.value.code == 2


def test_a_live_run_refuses_an_input_that_it_would_delete_first(monkeypatch, capsys):
    own_output = ["--plex-library-db", "/music/Lossless/com.plexapp.plugins.library.db"]
    with pytest.raises(SystemExit) as error:
        parse(monkeypatch, LIBRARY_OPTIONS + own_output)
    assert error.value.code == 2
    assert "--plex-library-db is a finished database of --output-dir" in capsys.readouterr().err
    # A dry run deletes nothing, and another output folder is safe.
    assert parse(monkeypatch, LIBRARY_OPTIONS + own_output + ["--dry-run"]).dry_run
    assert parse(monkeypatch, LIBRARY_OPTIONS + own_output + ["--output-dir", "/tmp/out"]).output_dir == Path("/tmp/out")


@pytest.mark.parametrize("value", ["on", "off"])
def test_locks_accept_on_and_off(monkeypatch, value):
    assert parse(monkeypatch, LIBRARY_OPTIONS + ["--locks", value]).locks == value

################################################################################
### Runs
################################################################################

def options_of(files, *extra):
    return [
        "--dir", str(files.music), "--library", "lossless", "--plex-library-db", str(files.library),
        "--plex-blobs-db", str(files.blobs), "--data-dir", str(files.root / "data"),
        "--catalog-dir", str(files.root / "catalogs"), "--extra-folders-file", str(files.extra), *extra,
    ]


def read_report(files):
    with (files.music / "plex_tagger_changes.csv").open(newline="") as handle:
        return {row["item_type"]: row for row in csv.DictReader(handle)}


def test_a_dry_run_writes_the_report_and_the_log_and_shows_nothing_but_the_steps(run_main, run_files, capsys, tmp_path):
    before = run_files.library.read_bytes()
    assert run_main(options_of(run_files, "--dry-run", "--test-server-dir", str(tmp_path / "not-mounted"))) == 0
    report = read_report(run_files)
    assert report["new_album"]["status"] == "planned" and report["new_album"]["count"] == "1"
    # The file holds the rows that a human reviews, in order, also those with a count of 0. The rest is in the log.
    assert list(report) == list(repair_library.SUMMARY_ROWS)
    assert report["merged_album"]["count"] == "1" and report["add_folder"]["count"] == "0"
    log = (run_files.music / "plex_tagger.log").read_text()
    assert f"Step {repair_library.DRY_RUN_STEPS} of {repair_library.DRY_RUN_STEPS}" in log
    assert "Run completed successfully" in log
    output = capsys.readouterr()
    assert output.out == "" and output.err == ""
    assert run_files.library.read_bytes() == before
    assert not (run_files.music / "com.plexapp.plugins.library.db").exists()


@pytest.mark.parametrize("option", ["--plex-library-db", "--plex-blobs-db"])
def test_a_missing_source_file_exits_3_and_names_it(run_main, run_files, option):
    assert run_main(options_of(run_files, "--dry-run", option, str(run_files.root / "nonexistent.db"))) == 3
    assert "nonexistent.db" in (run_files.music / "plex_tagger.log").read_text()


def test_a_folder_without_a_catalog_exits_3_and_names_the_catalog(run_main, run_files):
    (run_files.music / "catalog.db").unlink()
    assert run_main(options_of(run_files, "--dry-run")) == 3
    assert "catalog.db" in (run_files.music / "plex_tagger.log").read_text()


def test_a_library_without_a_section_exits_4(run_main, run_files):
    build_plex_library(run_files.library, lambda connection: connection.execute("DELETE FROM section_locations WHERE library_section_id = 10"))
    assert run_main(options_of(run_files, "--dry-run")) == 4
    assert "0 music sections" in (run_files.music / "plex_tagger.log").read_text()


def test_a_live_run_without_a_token_in_the_preferences_exits_4_and_copies_nothing(run_main, run_files, server_folder):
    server_folder.preferences.write_text('<Preferences ProcessedMachineIdentifier="x" />')
    assert run_main(options_of(run_files, "--test-server-dir", str(server_folder.dir))) == 4
    assert not (run_files.root / "catalogs").exists()


def test_an_error_stops_the_test_server_and_keeps_the_token_out_of_every_output(
    run_main, run_files, scratch_setup, monkeypatch, capsys
):
    def broken(run, args):
        raise PlexServerError(f"the server said no to {FAKE_TOKEN}", 500)

    monkeypatch.setattr(repair_library, "run_live", broken)
    assert run_main(options_of(run_files, *scratch_setup.arguments, "--log-level", "DEBUG")) == 1
    assert scratch_setup.docker.verbs()[-1] == "stop"
    log = (run_files.music / "plex_tagger.log").read_text()
    output = capsys.readouterr()
    for text in (log, (run_files.music / "plex_tagger_changes.csv").read_text(), output.out, output.err):
        assert FAKE_TOKEN not in text
    assert "[token removed]" in log
    # The terminal shows the error that stops the run, and nothing else.
    assert output.err.strip().splitlines() == ["ERROR: Plex server: the server said no to [token removed]"]


def test_an_unexpected_error_exits_1(run_main, run_files, monkeypatch):
    def broken(run, args):
        raise KeyError("unexpected")

    monkeypatch.setattr(repair_library, "run_dry", broken)
    assert run_main(options_of(run_files, "--dry-run")) == 1
    assert "Unexpected error" in (run_files.music / "plex_tagger.log").read_text()
