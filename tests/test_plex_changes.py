################################################################################
### test_plex_changes.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_changes.py: the Change record, the report, and RunContext.
################################################################################

import argparse
import csv

import pytest

from plex_changes import REPORT_COLUMNS, Change, RunContext, write_report

EXPECTED_COLUMNS = ["item_type", "count", "method", "status", "message"]


def make_change(**overrides) -> Change:
    values = dict(item_type="album_date", count=1, method="api")
    values.update(overrides)
    return Change(**values)

################################################################################
### Change and report
################################################################################

def test_a_new_change_is_planned_with_no_message():
    change = make_change()
    assert change.status == "planned"
    assert change.message == ""


def test_the_report_columns_are_in_the_planned_order_and_have_no_library_column():
    assert REPORT_COLUMNS == EXPECTED_COLUMNS
    assert "library" not in REPORT_COLUMNS


def test_a_report_without_changes_has_the_header_row_only(tmp_path):
    path = tmp_path / "report" / "plex_tagger_changes.csv"
    write_report([], path)
    assert path.read_text() == ",".join(EXPECTED_COLUMNS) + "\n"


def test_the_report_has_one_row_for_each_change_in_the_column_order(tmp_path):
    path = tmp_path / "plex_tagger_changes.csv"
    write_report([make_change(), make_change(count=40, item_type="track_date", message="a | b")], path)
    with path.open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert list(rows[0].keys()) == EXPECTED_COLUMNS
    assert rows[0]["item_type"] == "album_date"
    assert rows[1]["count"] == "40"
    assert rows[1]["message"] == "a | b"
    assert rows[0]["status"] == "planned"

################################################################################
### RunContext
################################################################################

def make_arguments(source_tree, **overrides) -> argparse.Namespace:
    values = dict(
        plex_library_db=source_tree["source"] / "com.plexapp.plugins.library.db",
        plex_blobs_db=source_tree["source"] / "com.plexapp.plugins.library.blobs.db",
        dir=source_tree["dir"], data_dir=source_tree["data"], catalog_dir=source_tree["catalog"], library="lossless",
        dry_run=True,
    )
    values.update(overrides)
    return argparse.Namespace(**values)


def test_the_context_of_a_dry_run_has_no_client(source_tree):
    context = RunContext.from_arguments(make_arguments(source_tree))
    try:
        assert context.client is None
        assert context.library == "lossless"
        assert context.sections == [10]
    finally:
        context.close()


def test_the_context_of_an_applying_run_has_no_client_until_the_server_is_ready(source_tree):
    context = RunContext.from_arguments(make_arguments(source_tree, dry_run=False))
    try:
        assert context.client is None
    finally:
        context.close()


def test_the_context_holds_only_the_library_of_the_run(source_tree):
    context = RunContext.from_arguments(make_arguments(source_tree, library="lossy", dir=source_tree["lossy_dir"]))
    try:
        assert context.library == "lossy"
        assert context.sections == [8]
        # The catalog is the one in the folder given with --dir.
        assert context.paths["catalog"] == source_tree["catalog"] / "catalog.db"
        assert context.catalog.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 3
    finally:
        context.close()


def test_the_catalog_is_read_from_the_dir_folder(source_tree, make_catalog_database):
    make_catalog_database(source_tree["lossy_dir"] / "catalog.db", tracks=7)
    context = RunContext.from_arguments(make_arguments(source_tree, library="lossy", dir=source_tree["lossy_dir"]))
    try:
        assert context.catalog.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 7
    finally:
        context.close()


def test_a_folder_without_a_catalog_raises(source_tree, tmp_path):
    with pytest.raises(FileNotFoundError, match="catalog.db"):
        RunContext.from_arguments(make_arguments(source_tree, dir=tmp_path / "empty"))


def test_a_selected_library_without_a_section_raises(source_tree, make_library_database):
    make_library_database(source_tree["source"] / "com.plexapp.plugins.library.db", sections=[(8, 8, "/volume1/TheLibrary/Audio/Lossy")])
    with pytest.raises(ValueError):
        RunContext.from_arguments(make_arguments(source_tree))
