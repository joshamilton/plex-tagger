#!/usr/bin/env python
################################################################################
### plex_changes.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The record of one row of the report, and the report of a run.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import csv
import logging
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Optional

# Local imports
from plex_tagger_helper import format_csv_value

################################################################################
### Constants
################################################################################

REPORT_FILE_NAME = "plex_tagger_changes.csv"
# planned: a dry run; applied: done; skipped: reported and not changed; passed and failed: the result of a check.
STATUSES = ["planned", "applied", "skipped", "passed", "failed"]

logger = logging.getLogger(__name__)

################################################################################
### The record of a change
################################################################################

@dataclass
class Change:
    """One row of the report: one kind of change in the library of the run.

    Attributes:
        item_type: The kind of change or check, for example "new_album", "track_titles", "delete_views", or
            "check_catalog" (the README lists every name)
        count: The number of items (or rows) that the change covers, or the number of problems of a check
        method: "sql", "api", or "check", or empty for a row that only reports a problem of the files or the catalog
        status: One of STATUSES
        message: Empty, or text that tells what to act on: every example, or the problems of a failed check
    """

    item_type: str
    count: Optional[int]
    method: str
    status: str = "planned"
    message: str = ""


# The columns of the report, in the order of the fields of Change. The message goes to the log only.
REPORT_COLUMNS = [f.name for f in fields(Change) if f.name != "message"]

################################################################################
### The report
################################################################################

def write_report(changes: list[Change], path: Path) -> None:
    """Write the changes of the run to one CSV file.

    The header row is written even when there are no changes, so an empty report
    shows that there is nothing to change. Ids stay text.

    Args:
        changes: The changes, in order
        path: The CSV file to write
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(REPORT_COLUMNS)
        for change in changes:
            writer.writerow([format_csv_value(getattr(change, column)) for column in REPORT_COLUMNS])
    logger.info(f"Report written: {path} ({len(changes)} change(s))")
