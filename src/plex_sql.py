#!/usr/bin/env python
################################################################################
### plex_sql.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The delete of the play state of the music and of every row that points at
### an item that does not exist (docs/plex-access.md, sections 2 and 4). It gives
### the SQL that Plex SQLite runs on the databases of the stopped test server
### (plex_sqlite.py), and it counts the rows with a read-only connection, for the
### dry run and for the checks of the finished databases.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import logging
import sqlite3
from dataclasses import dataclass, fields
from pathlib import Path

# Local imports
from plex_tagger_helper import compare_icu_root

################################################################################
### Constants
################################################################################

# The guids of the items of a music library, and so the guids of their play state, have this form.
GUID_PATTERN = "com.plexapp.agents.none://%"

logger = logging.getLogger(__name__)

################################################################################
### Records
################################################################################

@dataclass
class Deletions:
    """The number of rows that are deleted (or would be deleted) from each table.

    Attributes:
        settings: Rows of metadata_item_settings: the play state of music items, and rows that match no item
        views: Rows of metadata_item_views of the music sections
        play_queue_items: Rows of play_queue_items that point at a music item or at no item
        play_queues: Play queues that are left without an item
        taggings: Rows of taggings that point at no item or no tag
        media_items: Rows of media_items that point at no item
        media_parts: Rows of media_parts that lead to no item
        media_streams: Rows of media_streams that lead to no item
        blobs: Rows of the blobs database that lead to no media stream
    """

    settings: int = 0
    views: int = 0
    play_queue_items: int = 0
    play_queues: int = 0
    taggings: int = 0
    media_items: int = 0
    media_parts: int = 0
    media_streams: int = 0
    blobs: int = 0

    def as_rows(self) -> dict[str, int]:
        """Give the counts by the name of the row of the report (delete_<name>)."""
        return {f"delete_{item.name}": getattr(self, item.name) for item in fields(self)}

    def total(self) -> int:
        """The number of rows of all tables."""
        return sum(getattr(self, item.name) for item in fields(self))

################################################################################
### Connection
################################################################################

def open_read_only(path: Path) -> sqlite3.Connection:
    """Open a library or blobs database read-only, as a file that does not change (no -wal or -shm file is made).

    A stand-in for the collation icu_root is registered, so that a table with an index that uses it can be read.
    The stand-in is only right for reading: nothing may be written through it.

    Args:
        path: The database file. Nothing may write it while it is open.

    Returns:
        An open connection

    Raises:
        FileNotFoundError: If the file does not exist
    """
    if not path.exists():
        raise FileNotFoundError(f"Database file not found: {path}")
    connection = sqlite3.connect(f"file:{path.resolve()}?mode=ro&immutable=1", uri=True)
    connection.text_factory = lambda raw: raw.decode("utf-8", errors="replace")
    connection.create_collation("icu_root", compare_icu_root)
    return connection

################################################################################
### The rows to delete
################################################################################

def marks(values: list[int]) -> str:
    """Give the values of a list of section ids for an IN clause (the ids are whole numbers)."""
    return ", ".join(str(int(value)) for value in values)


def live_item(column: str, schema: str = "") -> str:
    """The SQL text that is true when a media item (its id is in the column) leads to a metadata item."""
    return (
        f"EXISTS (SELECT 1 FROM {schema}media_items mi JOIN {schema}metadata_items m ON m.id = mi.metadata_item_id "
        f"WHERE mi.id = {column})"
    )


def live_part(column: str, schema: str = "") -> str:
    """The SQL text that is true when a media part (its id is in the column) leads to a metadata item."""
    return (
        f"EXISTS (SELECT 1 FROM {schema}media_parts p JOIN {schema}media_items mi ON mi.id = p.media_item_id "
        f"JOIN {schema}metadata_items m ON m.id = mi.metadata_item_id WHERE p.id = {column})"
    )


def live_stream(column: str, schema: str = "") -> str:
    """The SQL text that is true when a media stream (its id is in the column) leads to a metadata item."""
    return (
        f"EXISTS (SELECT 1 FROM {schema}media_streams s WHERE s.id = {column} "
        f"AND {live_item('s.media_item_id', schema)} AND {live_part('s.media_part_id', schema)})"
    )


def where_clauses(music: list[int]) -> dict[str, str]:
    """Give the WHERE clause of each delete, for the music sections of the run.

    Args:
        music: The Plex section ids of the music library of the run

    Returns:
        The clauses by table. The play queues have none: they go when no item is left.
    """
    sections = marks(music)
    return {
        "metadata_item_settings": (
            f"guid LIKE '{GUID_PATTERN}' AND (NOT EXISTS (SELECT 1 FROM metadata_items m "
            f"WHERE m.guid = metadata_item_settings.guid) OR guid IN (SELECT guid FROM metadata_items "
            f"WHERE library_section_id IN ({sections})))"
        ),
        "metadata_item_views": f"library_section_id IN ({sections})",
        "play_queue_items": (
            f"metadata_item_id IS NOT NULL AND (NOT EXISTS (SELECT 1 FROM metadata_items m "
            f"WHERE m.id = play_queue_items.metadata_item_id) OR metadata_item_id IN (SELECT id FROM metadata_items "
            f"WHERE library_section_id IN ({sections})))"
        ),
        "taggings": (
            "NOT EXISTS (SELECT 1 FROM metadata_items m WHERE m.id = taggings.metadata_item_id) "
            "OR NOT EXISTS (SELECT 1 FROM tags t WHERE t.id = taggings.tag_id)"
        ),
        "media_items": "NOT EXISTS (SELECT 1 FROM metadata_items m WHERE m.id = media_items.metadata_item_id)",
        "media_parts": f"NOT {live_item('media_parts.media_item_id')}",
        "media_streams": (
            f"NOT {live_item('media_streams.media_item_id')} OR NOT {live_part('media_streams.media_part_id')}"
        ),
    }


def emptied_queues_clause(music: list[int]) -> str:
    """The SQL text of the play queues that the delete leaves without an item (a queue id of play_queue_items can
    have no row in play_queues, so the queues are counted from their own table)."""
    clause = where_clauses(music)["play_queue_items"]
    return (
        f"id IN (SELECT play_queue_id FROM play_queue_items WHERE {clause}) "
        f"AND id NOT IN (SELECT play_queue_id FROM play_queue_items WHERE NOT ({clause}) AND play_queue_id IS NOT NULL)"
    )


def deletion_statements(music: list[int]) -> list[str]:
    """Give the SQL statements that delete the play state of the music and the rows without an item.

    The order: the play state (settings, then views), the queues that the delete leaves without an item, the play
    queue items, the taggings, then the media rows (items, parts, streams). No trigger is on these tables (tested).
    The statements run in the transaction of the repair, after the plan.

    Args:
        music: The Plex section ids of the music library of the run

    Returns:
        The statements
    """
    clauses = where_clauses(music)
    return [
        f"DELETE FROM metadata_item_settings WHERE {clauses['metadata_item_settings']}",
        f"DELETE FROM metadata_item_views WHERE {clauses['metadata_item_views']}",
        f"DELETE FROM play_queues WHERE {emptied_queues_clause(music)}",
        f"DELETE FROM play_queue_items WHERE {clauses['play_queue_items']}",
        *[f"DELETE FROM {table} WHERE {clauses[table]}" for table in ("taggings", "media_items", "media_parts", "media_streams")],
    ]


def blob_statements(library_file: str) -> list[str]:
    """Give the SQL statements that delete the blobs of media streams that do not exist, in the blobs database.

    Args:
        library_file: The path of the edited library database, as the SQLite that runs the statements sees it

    Returns:
        The statements (the library database is attached as l)
    """
    return [
        f"ATTACH DATABASE '{library_file.replace(chr(39), chr(39) * 2)}' AS l",
        "DELETE FROM blobs WHERE linked_type = 'media_stream' "
        "AND NOT EXISTS (SELECT 1 FROM l.media_streams s WHERE s.id = blobs.linked_id)",
    ]

################################################################################
### Counts
################################################################################

def count_deletions(connection: sqlite3.Connection, music: list[int]) -> Deletions:
    """Count the rows that the delete removes, without a change (the dry run and the checks).

    Args:
        connection: A connection to the library database
        music: The Plex section ids of the music library of the run

    Returns:
        The counts. The blobs are not counted here (count_orphan_blobs).
    """
    clauses = where_clauses(music)
    counts = {
        table: connection.execute(f"SELECT COUNT(*) FROM {table} WHERE {clause}").fetchone()[0]
        for table, clause in clauses.items()
    }
    emptied = connection.execute(f"SELECT COUNT(*) FROM play_queues WHERE {emptied_queues_clause(music)}").fetchone()[0]
    return Deletions(
        counts["metadata_item_settings"], counts["metadata_item_views"], counts["play_queue_items"], emptied,
        counts["taggings"], counts["media_items"], counts["media_parts"], counts["media_streams"],
    )


def count_orphan_blobs(blobs_path: Path, library_path: Path, edited: bool) -> int:
    """Count the blobs of media streams that do not exist, read-only.

    Args:
        blobs_path: The blobs database
        library_path: The library database
        edited: True when the library database is the one that the delete has edited, so a stream is there or not.
            False for the database before the delete (the dry run): a stream counts as missing when it leads to no
            item (the delete removes it).

    Returns:
        The number of blobs
    """
    connection = open_read_only(blobs_path)
    try:
        connection.execute("ATTACH DATABASE ? AS l", (f"file:{library_path.resolve()}?mode=ro&immutable=1",))
        stream = (
            "EXISTS (SELECT 1 FROM l.media_streams s WHERE s.id = blobs.linked_id)" if edited
            else live_stream("blobs.linked_id", "l.")
        )
        return connection.execute(
            f"SELECT COUNT(*) FROM blobs WHERE linked_type = 'media_stream' AND NOT {stream}"
        ).fetchone()[0]
    finally:
        connection.close()


def check_no_leftovers(library_path: Path, blobs_path: Path, music: list[int]) -> list[str]:
    """Check that a pair of databases has no play state of the music and no row without an item.

    Args:
        library_path: The library database
        blobs_path: The blobs database
        music: The Plex section ids of the music library of the run

    Returns:
        The problems found. An empty list means that every check passed.
    """
    connection = open_read_only(library_path)
    try:
        left = count_deletions(connection, music)
    finally:
        connection.close()
    left.blobs = count_orphan_blobs(blobs_path, library_path, edited=True)
    return [f"{count} row(s) of {name[len('delete_'):]} are left that must be deleted" for name, count in left.as_rows().items() if count]
