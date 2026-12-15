#!/usr/bin/env python
################################################################################
### plex_changes.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The record of one change, the context of one run, and the report of changes.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import argparse
import csv
import logging
import sqlite3
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Optional

# Local imports
from plex_api import PlexClient
from plex_data import (
    find_library_sections,
    open_catalog,
    open_library_database,
    prepare_copies,
)
from plex_tagger_helper import CATALOG_FILE_NAME, format_csv_value

if TYPE_CHECKING:
    from scratch_server import ScratchServer

################################################################################
### Constants
################################################################################

REPORT_FILE_NAME = "plex_tagger_changes.csv"
STATUSES = ["planned", "applied", "skipped", "failed"]

logger = logging.getLogger(__name__)

################################################################################
### The record of a change
################################################################################

@dataclass
class Change:
    """One row of the report: one kind of change in the library of the run.

    Attributes:
        item_type: The kind of change, for example "rescan_track", "artist_title", "album_title", "merge_artist",
            "track_title", "track_number", "track_disc", "track_date", "clear_summary", "delete_settings",
            or "check_track_title"
        count: The number of items (or rows) that the change covers, or None when a dry run cannot predict it
        method: "api" or "sql", or empty for a row that only reports a problem of the files or the catalog
        status: "planned", "applied", "skipped", or "failed"
        message: Empty, or text that tells what to act on: every example, or the problems of a failed check
    """

    item_type: str
    count: Optional[int]
    method: str
    status: str = "planned"
    message: str = ""


# The columns of the report, in the order of the fields of Change.
REPORT_COLUMNS = [f.name for f in fields(Change)]

################################################################################
### The context of a run
################################################################################

@dataclass
class RunContext:
    """What the steps of one run need.

    Attributes:
        args: The parsed arguments
        paths: The paths of the working copies, by key
        library: The library the run works on, "lossless" or "lossy"
        sections: The Plex section ids of the library
        library_database: The read-only connection to the Plex library database
        catalog: The read-only connection to the catalog database of the library
        client: The Plex client of the test server. It is None in a dry run, and is set when the test server is ready
        scratch: The test server itself (the SQL step must stop and start it). It is None in a dry run
        report: The changes of the run, in order. The run fills it, and writes it to the report file
        state: What the steps keep between them, by name (for example the counts that its last check found)
    """

    args: argparse.Namespace
    paths: dict[str, Path]
    library: str
    sections: list[int]
    library_database: sqlite3.Connection
    catalog: sqlite3.Connection
    client: Optional[PlexClient] = None
    scratch: Optional["ScratchServer"] = None
    report: list[Change] = field(default_factory=list)
    state: dict = field(default_factory=dict)

    @classmethod
    def from_arguments(cls, args: argparse.Namespace) -> "RunContext":
        """Copy the newest databases and open the copies. The client is set later.

        Args:
            args: The parsed arguments

        Returns:
            The context of the run

        Raises:
            FileNotFoundError: If a source file is missing
            ValueError: If a copy fails its check, or the library has no section
        """
        sources = {
            "library": args.plex_library_db,
            "blobs": args.plex_blobs_db,
            "catalog": args.dir / CATALOG_FILE_NAME,
        }
        paths = prepare_copies(sources, args.data_dir, args.catalog_dir)

        library_database = open_library_database(paths["library"])
        try:
            sections = find_library_sections(library_database)[args.library]
            if not sections:
                raise ValueError(f"The Plex database has no music section for the {args.library} library")
            logger.info(f"The {args.library} library is Plex section {', '.join(str(i) for i in sections)}")
            catalog = open_catalog(paths["catalog"])
        except Exception:
            library_database.close()
            raise

        return cls(args, paths, args.library, sections, library_database, catalog)

    def close(self) -> None:
        """Close the connections to the working copies."""
        self.library_database.close()
        self.catalog.close()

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
