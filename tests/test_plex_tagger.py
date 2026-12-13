################################################################################
### test_plex_tagger.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_tagger.py: the arguments, the exit codes, the run loop, and
### the token. Folders are temporary, the server is a local stub, and the token
### is fake.
################################################################################

import csv
import sys
from types import SimpleNamespace

import pytest

import plex_tagger
from plex_changes import Change

from conftest import FAKE_SERVER_ID, FAKE_TOKEN

SERVER_OPTIONS = ["--server-id", FAKE_SERVER_ID, "--plex-token", FAKE_TOKEN]


def read_report(tree) -> list[dict]:
    with (tree["output"] / "plex_tagger_changes.csv").open(newline="") as handle:
        return list(csv.DictReader(handle))


def make_rule(changes=None, fail_at=None, error_text="the change failed", name="test-rule", method="api"):
    """Build a stand-in rule module. Change number `fail_at` (from 0) raises an error."""
    applied = []

    def find_changes(context):
        return [
            Change(name, "lossless", "album", str(i), 1, f"place {i}", "year", "1970", "1999", method)
            for i in range(changes or 0)
        ]

    def apply_change(change, context):
        if fail_at is not None and int(change.item_id) == fail_at:
            raise RuntimeError(error_text)
        applied.append(change.item_id)

    return SimpleNamespace(
        NAME=name, HELP="a test rule", METHOD=method, add_arguments=lambda parser: None,
        find_changes=find_changes, apply_change=apply_change, applied=applied,
    )

################################################################################
### Arguments
################################################################################

def test_defaults(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["plex_tagger.py", "--dry-run"])
    args = plex_tagger.parse_arguments()
    assert str(args.plex_library_db).endswith("Plug-in Support/Databases/com.plexapp.plugins.library.db")
    assert str(args.plex_blobs_db).endswith("Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db")
    assert str(args.lossless_catalog) == "/Volumes/TheLibrary/Audio/Lossless/catalog.db"
    assert str(args.lossy_catalog) == "/Volumes/TheLibrary/Audio/Lossy/catalog.db"
    assert str(args.data_dir) == "data/plex_db"
    assert str(args.catalog_dir) == "data/catalogs"
    assert args.library == "both"
    assert args.server_url is None and args.server_id is None and args.plex_token is None
    assert args.dry_run is True
    assert str(args.output_dir) == "results/plex_tagger"
    assert args.log_level == "INFO"
    assert str(args.log_file) == "logs/plex_tagger.log"


def test_changes_are_applied_by_default(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["plex_tagger.py"])
    assert plex_tagger.parse_arguments().dry_run is False


def test_a_wrong_library_is_a_usage_error(run_main, base_arguments):
    assert run_main(base_arguments + ["--dry-run", "--library", "classical"]) == 2


def test_help_exits_with_0(run_main, capsys):
    assert run_main(["--help"]) == 0
    assert "--dry-run" in capsys.readouterr().out

################################################################################
### Exit codes
################################################################################

def test_a_run_without_options_exits_2_and_copies_nothing(run_main, base_arguments, source_tree):
    assert run_main(base_arguments) == 2
    assert not source_tree["data"].exists()
    assert not source_tree["catalog"].exists()


@pytest.mark.parametrize("given,missing", [
    (["--server-url", "http://127.0.0.1:1", "--server-id", "x"], "--plex-token"),
    (["--server-url", "http://127.0.0.1:1", "--plex-token", FAKE_TOKEN], "--server-id"),
    (["--server-id", "x", "--plex-token", FAKE_TOKEN], "--server-url"),
])
def test_a_missing_server_option_exits_2_and_names_it(run_main, base_arguments, source_tree, given, missing):
    assert run_main(base_arguments + given) == 2
    log = source_tree["log"].read_text()
    assert missing in log
    assert FAKE_TOKEN not in log
    assert not source_tree["data"].exists()


def test_a_dry_run_needs_no_server_options(run_main, base_arguments, source_tree):
    assert run_main(base_arguments + ["--dry-run"]) == 0
    assert read_report(source_tree) == []


@pytest.mark.parametrize("option", ["--plex-library-db", "--plex-blobs-db", "--lossless-catalog", "--lossy-catalog"])
def test_a_missing_source_file_exits_3_and_names_it(run_main, base_arguments, source_tree, option):
    arguments = base_arguments + ["--dry-run", option, str(source_tree["source"] / "nonexistent.db")]
    assert run_main(arguments) == 3
    assert "nonexistent.db" in source_tree["log"].read_text()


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
    def broken(context, rules, report_path):
        raise KeyError("something unexpected")

    monkeypatch.setattr(plex_tagger, "run_rules", broken)
    assert run_main(base_arguments + ["--dry-run"]) == 1

################################################################################
### Dry run and copies
################################################################################

def test_a_dry_run_copies_the_databases_writes_the_report_and_the_log(run_main, base_arguments, source_tree):
    assert run_main(base_arguments + ["--dry-run"]) == 0
    assert (source_tree["data"] / "com.plexapp.plugins.library.db").exists()
    assert (source_tree["data"] / "com.plexapp.plugins.library.blobs.db").exists()
    assert (source_tree["catalog"] / "lossless_catalog.db").exists()
    assert (source_tree["catalog"] / "lossy_catalog.db").exists()
    assert (source_tree["output"] / "plex_tagger_changes.csv").read_text().startswith("rule,library,")
    log = source_tree["log"].read_text()
    assert "duplicate-artists: the rule is not implemented" in log
    assert "Run completed successfully" in log


def test_a_second_run_copies_every_file_again(run_main, base_arguments, source_tree, make_catalog_database):
    assert run_main(base_arguments + ["--dry-run"]) == 0
    make_catalog_database(source_tree["catalog_source"] / "Lossy" / "catalog.db", tracks=9)
    assert run_main(base_arguments + ["--dry-run"]) == 0
    import sqlite3
    connection = sqlite3.connect(source_tree["catalog"] / "lossy_catalog.db")
    assert connection.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 9
    connection.close()
    assert source_tree["log"].read_text().count("Copying") == 4


def test_the_library_option_limits_the_libraries_in_the_log(run_main, base_arguments, source_tree):
    assert run_main(base_arguments + ["--dry-run", "--library", "lossy"]) == 0
    log = source_tree["log"].read_text()
    assert "The lossy library is Plex section 8" in log
    assert "The lossless library" not in log

################################################################################
### Identity check
################################################################################

def test_the_right_server_id_runs_to_the_end(run_main, base_arguments, source_tree, fake_server):
    assert run_main(base_arguments + ["--server-url", fake_server.url] + SERVER_OPTIONS) == 0
    assert "Identity check passed" in source_tree["log"].read_text()
    assert read_report(source_tree) == []


def test_a_wrong_server_id_exits_1_and_sends_no_token(run_main, base_arguments, source_tree, fake_server):
    arguments = base_arguments + ["--server-url", fake_server.url, "--server-id", "production-id", "--plex-token", FAKE_TOKEN]
    assert run_main(arguments) == 1
    log = source_tree["log"].read_text()
    assert "production-id" in log and FAKE_SERVER_ID in log
    assert FAKE_TOKEN not in log
    assert all("X-Plex-Token" not in headers for _, _, headers in fake_server.requests)
    # Nothing is sent but the identity request.
    assert [path for _, path, _ in fake_server.requests] == ["/identity"]


def test_a_server_that_does_not_answer_exits_1(run_main, base_arguments, closed_server_url):
    assert run_main(base_arguments + ["--server-url", closed_server_url] + SERVER_OPTIONS) == 1


def test_a_wrong_server_stops_the_run_before_any_rule(run_main, base_arguments, fake_server, monkeypatch):
    rule = make_rule(changes=2)
    monkeypatch.setattr(plex_tagger, "RULES", [rule])
    arguments = base_arguments + ["--server-url", fake_server.url, "--server-id", "production-id", "--plex-token", FAKE_TOKEN]
    assert run_main(arguments) == 1
    assert rule.applied == []

################################################################################
### Run loop
################################################################################

def test_every_rule_runs_in_order(run_main, base_arguments, source_tree, monkeypatch):
    first, second = make_rule(changes=1, name="first"), make_rule(changes=2, name="second")
    monkeypatch.setattr(plex_tagger, "RULES", [first, second])
    assert run_main(base_arguments + ["--dry-run"]) == 0
    assert [row["rule"] for row in read_report(source_tree)] == ["first", "second", "second"]
    assert {row["status"] for row in read_report(source_tree)} == {"planned"}
    assert first.applied == [] and second.applied == []


def test_changes_are_applied_and_marked_applied(run_main, base_arguments, source_tree, fake_server, monkeypatch):
    rule = make_rule(changes=3)
    monkeypatch.setattr(plex_tagger, "RULES", [rule])
    assert run_main(base_arguments + ["--server-url", fake_server.url] + SERVER_OPTIONS) == 0
    assert rule.applied == ["0", "1", "2"]
    assert [row["status"] for row in read_report(source_tree)] == ["applied"] * 3


def test_the_first_failed_change_stops_the_run_and_the_report_is_written(
    run_main, base_arguments, source_tree, fake_server, monkeypatch
):
    failing = make_rule(changes=4, fail_at=1, name="failing")
    later = make_rule(changes=1, name="later")
    monkeypatch.setattr(plex_tagger, "RULES", [failing, later])
    assert run_main(base_arguments + ["--server-url", fake_server.url] + SERVER_OPTIONS) == 1
    rows = read_report(source_tree)
    assert [row["status"] for row in rows] == ["applied", "failed", "planned", "planned"]
    assert rows[1]["message"] == "the change failed"
    assert failing.applied == ["0"]
    assert later.applied == []
    # The later rule did not run, so it has no row in the report.
    assert "later" not in [row["rule"] for row in rows]


def test_a_rule_that_needs_sql_stops_a_run_that_applies_changes(run_main, base_arguments, source_tree, fake_server, monkeypatch):
    monkeypatch.setattr(plex_tagger, "RULES", [make_rule(changes=1, method="sql")])
    assert run_main(base_arguments + ["--server-url", fake_server.url] + SERVER_OPTIONS) == 1
    assert "SQL changes are not supported yet" in source_tree["log"].read_text()
    assert not source_tree["data"].exists()
    # In a dry run the same rule is fine.
    assert run_main(base_arguments + ["--dry-run"]) == 0

################################################################################
### Token
################################################################################

def test_the_token_is_not_in_the_log_the_report_or_the_output(
    run_main, base_arguments, source_tree, fake_server, monkeypatch, capsys
):
    # The failing rule puts the token in its error message, which is the worst case.
    rule = make_rule(changes=2, fail_at=0, error_text=f"the server said no to {FAKE_TOKEN}")
    monkeypatch.setattr(plex_tagger, "RULES", [rule])
    assert run_main(base_arguments + ["--server-url", fake_server.url] + SERVER_OPTIONS + ["--log-level", "DEBUG"]) == 1
    output = capsys.readouterr()
    assert FAKE_TOKEN not in source_tree["log"].read_text()
    assert FAKE_TOKEN not in (source_tree["output"] / "plex_tagger_changes.csv").read_text()
    assert FAKE_TOKEN not in output.out
    assert FAKE_TOKEN not in output.err
    assert "[token removed]" in read_report(source_tree)[0]["message"]


def test_the_token_is_not_in_the_log_after_an_unexpected_error(run_main, base_arguments, source_tree, fake_server, monkeypatch, capsys):
    def broken(context, rules, report_path):
        raise KeyError(f"unexpected {FAKE_TOKEN}")

    monkeypatch.setattr(plex_tagger, "run_rules", broken)
    assert run_main(base_arguments + ["--server-url", fake_server.url] + SERVER_OPTIONS) == 1
    output = capsys.readouterr()
    assert "Unexpected error" in source_tree["log"].read_text()
    assert FAKE_TOKEN not in source_tree["log"].read_text()
    assert FAKE_TOKEN not in output.err


def test_the_token_is_not_in_the_log_of_a_plain_run(run_main, base_arguments, source_tree, fake_server, capsys):
    assert run_main(base_arguments + ["--server-url", fake_server.url] + SERVER_OPTIONS + ["--log-level", "DEBUG"]) == 0
    assert FAKE_TOKEN not in source_tree["log"].read_text()
    assert FAKE_TOKEN not in capsys.readouterr().err
