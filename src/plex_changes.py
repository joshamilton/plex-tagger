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
from typing import Optional

# Local imports
from plex_api import PlexClient
from plex_data import (
    LIBRARIES,
    find_library_sections,
    open_catalog,
    open_library_database,
    prepare_copies,
)
from plex_tagger_helper import format_csv_value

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
    """One change that a rule wants to make, or a batch of the same change.

    Attributes:
        rule: The NAME of the rule
        library: "lossless" or "lossy"
        item_type: "artist", "album", "track", or "play_state"
        item_id: The Plex row id as text, or empty for a batch
        count: The number of items the change covers (1 for one item)
        where: A readable place: the artist name, the album folder path, or the scope of a batch
        field: The field to change, for example "merge" or "year"
        old_value: The value now, as text
        new_value: The value wanted, as text
        method: "api" or "sql"
        status: "planned", "applied", "skipped", or "failed"
        message: Empty, or the reason for "skipped" or "failed"
    """

    rule: str
    library: str
    item_type: str
    item_id: str
    count: int
    where: str
    field: str
    old_value: str
    new_value: str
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
    """What every rule needs in one run.

    Attributes:
        args: The parsed arguments
        paths: The paths of the working copies, by key
        libraries: The libraries the rules work on
        sections: The Plex section ids of each selected library
        library_database: The read-only connection to the Plex library database
        catalogs: The read-only connection to the catalog database of each selected library
        client: The Plex client, or None in a dry run
    """

    args: argparse.Namespace
    paths: dict[str, Path]
    libraries: list[str]
    sections: dict[str, list[int]]
    library_database: sqlite3.Connection
    catalogs: dict[str, sqlite3.Connection] = field(default_factory=dict)
    client: Optional[PlexClient] = None

    @classmethod
    def from_arguments(cls, args: argparse.Namespace) -> "RunContext":
        """Copy the newest databases, open the copies, and build the client.

        Args:
            args: The parsed arguments

        Returns:
            The context of the run

        Raises:
            FileNotFoundError: If a source file is missing
            ValueError: If a copy fails its check, or a selected library has no section
        """
        sources = {
            "library": args.plex_library_db,
            "blobs": args.plex_blobs_db,
            "lossless_catalog": args.lossless_catalog,
            "lossy_catalog": args.lossy_catalog,
        }
        paths = prepare_copies(sources, args.data_dir, args.catalog_dir)
        libraries = LIBRARIES if args.library == "both" else [args.library]

        library_database = open_library_database(paths["library"])
        try:
            all_sections = find_library_sections(library_database)
            sections = {library: all_sections[library] for library in libraries}
            for library, ids in sections.items():
                if not ids:
                    raise ValueError(f"The Plex database has no music section for the {library} library")
                logger.info(f"The {library} library is Plex section {', '.join(str(i) for i in ids)}")
            catalogs = {library: open_catalog(paths[f"{library}_catalog"]) for library in libraries}
        except Exception:
            library_database.close()
            raise

        client = None
        if not args.dry_run:
            client = PlexClient(args.server_url, args.plex_token)
        return cls(args, paths, libraries, sections, library_database, catalogs, client)

    def close(self) -> None:
        """Close the connections to the working copies."""
        self.library_database.close()
        for connection in self.catalogs.values():
            connection.close()

################################################################################
### The report
################################################################################

def write_report(changes: list[Change], path: Path) -> None:
    """Write the changes of all rules to one CSV file.

    The header row is written even when there are no changes, so an empty report
    shows that every rule holds. Ids stay text.

    Args:
        changes: The changes, in the order of the rules
        path: The CSV file to write
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(REPORT_COLUMNS)
        for change in changes:
            writer.writerow([format_csv_value(getattr(change, column)) for column in REPORT_COLUMNS])
    logger.info(f"Report written: {path} ({len(changes)} change(s))")
