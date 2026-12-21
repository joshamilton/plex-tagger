################################################################################
### test_plex_changes.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_changes.py: the Change record and the report.
################################################################################

import csv

from plex_changes import REPORT_COLUMNS, Change, write_report

EXPECTED_COLUMNS = ["item_type", "count", "method", "status"]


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
    assert "message" not in rows[1]
    assert rows[0]["status"] == "planned"
