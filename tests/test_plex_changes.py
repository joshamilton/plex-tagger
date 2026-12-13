################################################################################
### test_plex_changes.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_changes.py: the Change record, the report, and RunContext.
################################################################################

import argparse
import csv

import pytest

from plex_changes import REPORT_COLUMNS, Change, RunContext, write_report

EXPECTED_COLUMNS = [
    "rule", "library", "item_type", "item_id", "count", "where", "field",
    "old_value", "new_value", "method", "status", "message",
]


def make_change(**overrides) -> Change:
    values = dict(
        rule="test-rule", library="lossless", item_type="album", item_id="00123", count=1,
        where="Artist/[1999] Album", field="year", old_value="1970", new_value="1999", method="api",
    )
    values.update(overrides)
    return Change(**values)

################################################################################
### Change and report
################################################################################

def test_a_new_change_is_planned_with_no_message():
    change = make_change()
    assert change.status == "planned"
    assert change.message == ""


def test_the_report_columns_are_in_the_planned_order():
    assert REPORT_COLUMNS == EXPECTED_COLUMNS


def test_a_report_without_changes_has_the_header_row_only(tmp_path):
    path = tmp_path / "report" / "plex_tagger_changes.csv"
    write_report([], path)
    assert path.read_text() == ",".join(EXPECTED_COLUMNS) + "\n"


def test_the_report_keeps_ids_as_text_and_the_column_order(tmp_path):
    path = tmp_path / "plex_tagger_changes.csv"
    write_report([make_change(item_id="00123"), make_change(item_id="", count=40, item_type="track")], path)
    with path.open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert list(rows[0].keys()) == EXPECTED_COLUMNS
    assert rows[0]["item_id"] == "00123"
    assert rows[1]["item_id"] == ""
    assert rows[1]["count"] == "40"
    assert rows[0]["status"] == "planned"

################################################################################
### RunContext
################################################################################

def make_arguments(source_tree, **overrides) -> argparse.Namespace:
    values = dict(
        plex_library_db=source_tree["source"] / "com.plexapp.plugins.library.db",
        plex_blobs_db=source_tree["source"] / "com.plexapp.plugins.library.blobs.db",
        lossless_catalog=source_tree["catalog_source"] / "Lossless" / "catalog.db",
        lossy_catalog=source_tree["catalog_source"] / "Lossy" / "catalog.db",
        data_dir=source_tree["data"], catalog_dir=source_tree["catalog"], library="both",
        dry_run=True, server_url=None, server_id=None, plex_token=None,
    )
    values.update(overrides)
    return argparse.Namespace(**values)


def test_the_context_of_a_dry_run_has_no_client(source_tree):
    context = RunContext.from_arguments(make_arguments(source_tree))
    try:
        assert context.client is None
        assert context.libraries == ["lossless", "lossy"]
        assert context.sections == {"lossless": [10], "lossy": [8]}
        assert set(context.catalogs) == {"lossless", "lossy"}
    finally:
        context.close()


def test_the_context_builds_a_client_unless_dry_run(source_tree):
    arguments = make_arguments(source_tree, dry_run=False, server_url="http://127.0.0.1:1", server_id="x", plex_token="FAKE")
    context = RunContext.from_arguments(arguments)
    try:
        assert context.client is not None
    finally:
        context.close()


def test_the_context_holds_only_the_selected_library(source_tree):
    context = RunContext.from_arguments(make_arguments(source_tree, library="lossy"))
    try:
        assert context.libraries == ["lossy"]
        assert context.sections == {"lossy": [8]}
        assert set(context.catalogs) == {"lossy"}
    finally:
        context.close()


def test_a_selected_library_without_a_section_raises(source_tree, make_library_database):
    make_library_database(source_tree["source"] / "com.plexapp.plugins.library.db", sections=[(8, 8, "/volume1/TheLibrary/Audio/Lossy")])
    with pytest.raises(ValueError):
        RunContext.from_arguments(make_arguments(source_tree, library="lossless"))
