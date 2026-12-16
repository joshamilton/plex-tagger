#!/usr/bin/env python
################################################################################
### plex_sql.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### SQL on copies of the Plex databases of the stopped test server. Two jobs, both
### without a call in the Plex API (docs/plex-access.md, sections 2 and 4). The first:
### separate every album row that holds the tracks of more than one album folder.
### The second: delete all play state of the music and every row that points at an
### item that does not exist. The functions here only edit a file that the caller
### names. They never touch a server or a production file.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import collections
import hashlib
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

# Local imports
from plex_data import album_folder, relative_path
from plex_tagger_helper import check_database, compare_icu_root

################################################################################
### Constants
################################################################################

ALBUM_TYPE = 9
TRACK_TYPE = 10

# The one trigger that an insert into metadata_items fires. A standard SQLite cannot run it,
# because it writes to a full-text table with a tokenizer that only Plex has.
INSERT_TRIGGER = "fts4_metadata_titles_after_insert_icu"
TRIGGER_COUNT = 8

# The guids of the items of a music library, and so the guids of their play state, have this form.
GUID_PATTERN = "com.plexapp.agents.none://%"

ALBUM_GUID = "com.plexapp.agents.none://{album_id}?lang=xn"
PLACEHOLDER_GUID = "local://%"
DUPLICATE_GUID_LIMIT = 10
TRACK_GUID_PREFIX = re.compile(r"^(com\.plexapp\.agents\.none://)\d+(/.*)$")

# The number of ticks that a bar gets from the delete step (one for each statement of delete_rows) and from the
# checks of the delete step (one for each part of check_deletions), and the size of a batch of blob deletes.
DELETE_STATEMENTS = 8
DELETION_CHECKS = 4
BLOB_BATCH = 500
LEFTOVER_CHECKS = 2

logger = logging.getLogger(__name__)

# The tables of the delete step, and the table of the blobs database.
DELETE_TABLES = [
    "metadata_item_settings", "metadata_item_views", "play_queue_items", "play_queues", "taggings", "media_items",
    "media_parts", "media_streams",
]

################################################################################
### Records
################################################################################

@dataclass
class Separation:
    """One album folder that leaves a row that holds more than one folder.

    Attributes:
        library: "lossless" or "lossy"
        section: The Plex section id
        artist: The title of the artist row of the album
        title: The title of the album row
        folder: The album folder below the library folder
        old_row: The row that held the folder with others
        new_row: The row that holds the folder now (an existing row, or a new one)
        created: True when new_row was created for this folder
        tracks: The row ids of the tracks that move
    """

    library: str
    section: int
    artist: str
    title: str
    folder: str
    old_row: int
    new_row: int = 0
    created: bool = False
    tracks: Optional[list[int]] = None

################################################################################
### Connection
################################################################################

def open_writable_database(path: Path) -> sqlite3.Connection:
    """Open a copy of the Plex library database for writing.

    A stand-in for the collation icu_root is registered, because an index of
    metadata_items uses it. The stand-in ignores case. A new row has the same
    title_sort as its twin, so its index entry sorts next to the twin under any
    ordering. The transactions are controlled by the caller.

    Args:
        path: The file to edit. It must be a copy, never a production file.

    Returns:
        An open connection

    Raises:
        FileNotFoundError: If the file does not exist
    """
    if not path.exists():
        raise FileNotFoundError(f"Database file not found: {path}")
    connection = sqlite3.connect(path, isolation_level=None)
    connection.text_factory = lambda raw: raw.decode("utf-8", errors="replace")
    connection.create_collation("icu_root", compare_icu_root)
    return connection

################################################################################
### Read functions
################################################################################

def read_album_rows(connection: sqlite3.Connection, section: int, library: str) -> dict[int, dict]:
    """Read the album rows of one section with the album folders of their tracks.

    Args:
        connection: A connection to the library database
        section: The Plex section id
        library: "lossless" or "lossy"

    Returns:
        The rows by row id. Each holds "artist_id", "title", and "folders": a dict from the album
        folder below the library folder to the sorted row ids of the tracks of that folder.
    """
    rows: dict[int, dict] = {}
    for row_id, parent_id, title in connection.execute(
        "SELECT id, parent_id, title FROM metadata_items WHERE metadata_type = ? AND library_section_id = ?",
        (ALBUM_TYPE, section),
    ):
        rows[row_id] = {"artist_id": parent_id, "title": title, "folders": collections.defaultdict(list)}
    tracks = connection.execute(
        "SELECT t.id, t.parent_id, MIN(mp.file) FROM metadata_items t "
        "JOIN media_items mi ON mi.metadata_item_id = t.id "
        "JOIN media_parts mp ON mp.media_item_id = mi.id "
        "WHERE t.metadata_type = ? AND t.library_section_id = ? GROUP BY t.id ORDER BY t.id",
        (TRACK_TYPE, section),
    )
    for track_id, album_id, file in tracks:
        if album_id in rows:
            rows[album_id]["folders"][album_folder(relative_path(file, library))].append(track_id)
    return rows


def read_title(connection: sqlite3.Connection, row_id: int) -> str:
    """Read the title of one row.

    Args:
        connection: A connection to the library database
        row_id: The row id

    Returns:
        The title, or an empty text when there is no such row
    """
    row = connection.execute("SELECT title FROM metadata_items WHERE id = ?", (row_id,)).fetchone()
    return row[0] if row else ""


def count_rows(connection: sqlite3.Connection) -> dict[tuple[int, int], int]:
    """Count the rows of metadata_items for each section and type.

    Args:
        connection: A connection to the library database

    Returns:
        The count by (section id, metadata type)
    """
    rows = connection.execute(
        "SELECT library_section_id, metadata_type, COUNT(*) FROM metadata_items GROUP BY 1, 2"
    ).fetchall()
    return {(section, kind): count for section, kind, count in rows}

################################################################################
### Plan
################################################################################

def plan_separations(connection: sqlite3.Connection, section: int, library: str) -> list[Separation]:
    """Find the rows that hold more than one album folder and say where each extra folder goes.

    A group is the rows of one section with the same artist row and the same title. In
    each mixed row the folder with the most tracks keeps the row (ties: the folder whose
    path sorts first). Every other folder goes to the lowest row of the group that holds
    only that folder or keeps that folder, or to a new row (one for each folder and group).

    Args:
        connection: A connection to the library database
        section: The Plex section id
        library: "lossless" or "lossy"

    Returns:
        One separation for each folder that moves, in the order of the rows

    Raises:
        ValueError: If a mixed row would be left without a track
    """
    rows = read_album_rows(connection, section, library)
    groups: dict[tuple, list[int]] = collections.defaultdict(list)
    for row_id, row in sorted(rows.items()):
        groups[(row["artist_id"], row["title"])].append(row_id)

    separations: list[Separation] = []
    for (artist_id, title), row_ids in groups.items():
        if not any(len(rows[row_id]["folders"]) > 1 for row_id in row_ids):
            continue
        # The folder that each row keeps: its only folder, or its folder with the most tracks.
        keeps: dict[int, str] = {}
        for row_id in row_ids:
            folders = rows[row_id]["folders"]
            if folders:
                keeps[row_id] = min(folders, key=lambda folder: (-len(folders[folder]), folder))
        homes: dict[str, int] = {}
        for row_id in row_ids:
            if row_id in keeps:
                homes.setdefault(keeps[row_id], row_id)
        artist = read_title(connection, artist_id)
        for row_id in row_ids:
            folders = rows[row_id]["folders"]
            if len(folders) < 2:
                continue
            if homes[keeps[row_id]] != row_id:
                raise ValueError(
                    f"Album row {row_id} ({artist!r}, {title!r}) would be left without a track, "
                    f"because its main folder {keeps[row_id]!r} has the lower row {homes[keeps[row_id]]}"
                )
            for folder in sorted(folders):
                if folder == keeps[row_id]:
                    continue
                separations.append(
                    Separation(
                        library, section, artist, title, folder, row_id,
                        new_row=homes.get(folder, 0), tracks=sorted(folders[folder]),
                    )
                )
    return separations

################################################################################
### Placeholder guids
################################################################################

def repair_placeholder_guids(connection: sqlite3.Connection, sections: list[int]) -> int:
    """Give every item that still has a placeholder guid (local://<row id>) its final guid, in one transaction.

    A scan gives a new item a placeholder. The music agent replaces it when it updates the album, and a track that
    the scanner adds after that update keeps its placeholder (seen on a library with box sets). The final guids are
    (tested on a copy, all other items of the library follow them):

    - track: com.plexapp.agents.none://<album row>/<disc, or -1 when it has none>/<track number>?lang=<language>
    - album and artist: com.plexapp.agents.none://<row>?lang=<language>

    The language is the language of the library section. No trigger fires for a change of guid.

    Args:
        connection: A connection to the library database (not inside a transaction)
        sections: The Plex section ids to repair

    Returns:
        The number of rows repaired (0 when no row has a placeholder)

    Raises:
        ValueError: If a placeholder track has no track number, or a section has no language, or a repaired guid
            is not unique. The transaction is rolled back.
    """
    connection.execute("BEGIN")
    try:
        repaired = 0
        for section in sections:
            row = connection.execute("SELECT language FROM library_sections WHERE id = ?", (section,)).fetchone()
            if row is None or not row[0]:
                raise ValueError(f"Section {section} has no language in library_sections")
            language = row[0]
            no_number = connection.execute(
                "SELECT id FROM metadata_items WHERE library_section_id = ? AND metadata_type = ? AND guid LIKE ? "
                "AND \"index\" IS NULL LIMIT 1", (section, TRACK_TYPE, PLACEHOLDER_GUID),
            ).fetchone()
            if no_number is not None:
                raise ValueError(f"Track {no_number[0]} has a placeholder guid and no track number, so its guid cannot be made")
            repaired += connection.execute(
                "UPDATE metadata_items SET guid = 'com.plexapp.agents.none://' || parent_id || '/' || "
                "COALESCE(absolute_index, -1) || '/' || \"index\" || '?lang=' || ? "
                "WHERE library_section_id = ? AND metadata_type = ? AND guid LIKE ?",
                (language, section, TRACK_TYPE, PLACEHOLDER_GUID),
            ).rowcount
            repaired += connection.execute(
                "UPDATE metadata_items SET guid = 'com.plexapp.agents.none://' || id || '?lang=' || ? "
                "WHERE library_section_id = ? AND metadata_type IN (8, 9) AND guid LIKE ?",
                (language, section, PLACEHOLDER_GUID),
            ).rowcount
        if repaired:
            check_unique_track_guids(connection, sections)
        connection.execute("COMMIT")
        return repaired
    except BaseException:
        connection.execute("ROLLBACK")
        raise


def count_placeholder_guids(connection: sqlite3.Connection, sections: list[int]) -> int:
    """Count the artists, albums, and tracks of sections that still have a placeholder guid.

    Args:
        connection: A connection to the library database
        sections: The Plex section ids

    Returns:
        The number of rows
    """
    return connection.execute(
        f"SELECT COUNT(*) FROM metadata_items WHERE library_section_id IN ({marks(sections)}) "
        f"AND metadata_type IN (8, 9, 10) AND guid LIKE ?", (*sections, PLACEHOLDER_GUID),
    ).fetchone()[0]


def read_track_paths(library_path: Path, section: int, library: str) -> set[str]:
    """Read the paths of the tracks of a section from a database file of a stopped server (read only).

    Args:
        library_path: The library database file of the test server. The server must be stopped, so that the file is complete.
        section: The Plex section id
        library: "lossless" or "lossy"

    Returns:
        The paths of the files below the library folder, as NFC text. A file outside the library folder is left out.
    """
    connection = sqlite3.connect(f"file:{library_path}?mode=ro&immutable=1", uri=True)
    try:
        rows = connection.execute(
            "SELECT mp.file FROM metadata_items t JOIN media_items mi ON mi.metadata_item_id = t.id "
            "JOIN media_parts mp ON mp.media_item_id = mi.id "
            "WHERE t.library_section_id = ? AND t.metadata_type = ? AND t.deleted_at IS NULL AND mp.deleted_at IS NULL",
            (section, TRACK_TYPE),
        ).fetchall()
    finally:
        connection.close()
    paths = set()
    for (file,) in rows:
        try:
            paths.add(relative_path(file, library))
        except ValueError:
            continue
    return paths

################################################################################
### Edit functions
################################################################################

def create_album_row(connection: sqlite3.Connection, template_id: int) -> int:
    """Create an album row as a copy of another one (tested: docs/plex-access.md, section 2, item 6).

    The copy has a new id from SQLite, a guid with the new id, and a new hash. Its
    taggings (the genres) are copied. The trigger of the insert is dropped for
    the insert and created again, so the call must run inside a transaction.

    Args:
        connection: A connection to the library database, inside a transaction
        template_id: The row to copy

    Returns:
        The id of the new row

    Raises:
        ValueError: If the template row or the insert trigger does not exist
    """
    trigger = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = ?", (INSERT_TRIGGER,)
    ).fetchone()
    if trigger is None:
        raise ValueError(f"The database has no trigger {INSERT_TRIGGER}")
    columns = [
        row[1] for row in connection.execute("PRAGMA table_info(metadata_items)") if row[1] != "id"
    ]
    names = ", ".join(f'"{column}"' for column in columns)
    connection.execute(f"DROP TRIGGER {INSERT_TRIGGER}")
    cursor = connection.execute(
        f"INSERT INTO metadata_items ({names}) SELECT {names} FROM metadata_items WHERE id = ?", (template_id,)
    )
    if cursor.rowcount != 1:
        raise ValueError(f"Album row {template_id} is not in the database")
    new_id = cursor.lastrowid
    guid = ALBUM_GUID.format(album_id=new_id)
    connection.execute(
        "UPDATE metadata_items SET guid = ?, hash = ? WHERE id = ?",
        (guid, hashlib.sha1(guid.encode()).hexdigest(), new_id),
    )
    connection.execute(
        "INSERT INTO taggings (metadata_item_id, tag_id, \"index\", text, time_offset, end_time_offset, "
        "thumb_url, created_at, extra_data) "
        "SELECT ?, tag_id, \"index\", text, time_offset, end_time_offset, thumb_url, created_at, extra_data "
        "FROM taggings WHERE metadata_item_id = ?",
        (new_id, template_id),
    )
    connection.execute(trigger[0])
    return new_id


def move_track(connection: sqlite3.Connection, track_id: int, album_id: int) -> None:
    """Move a track to another album row. The album id in the guid of the track is replaced.

    No trigger fires for a change of parent_id and guid (tested). The guid may clash with the guid of another
    track for a while, until that track moves too, so the check for duplicate guids is made once at the end of
    separate_albums (check_unique_track_guids).

    Args:
        connection: A connection to the library database, inside a transaction
        track_id: The track row
        album_id: The album row that gets the track

    Raises:
        ValueError: If the track has no guid of the known form
    """
    row = connection.execute("SELECT guid FROM metadata_items WHERE id = ?", (track_id,)).fetchone()
    match = TRACK_GUID_PREFIX.match(row[0] or "") if row else None
    if match is None:
        raise ValueError(f"Track {track_id} has no guid of the form <prefix>://<album id>/<disc>/<number>")
    guid = f"{match.group(1)}{album_id}{match.group(2)}"
    connection.execute("UPDATE metadata_items SET parent_id = ?, guid = ? WHERE id = ?", (album_id, guid, track_id))


def check_unique_track_guids(connection: sqlite3.Connection, sections: list[int]) -> None:
    """Stop when two tracks of the same section have the same guid.

    Args:
        connection: A connection to the library database
        sections: The Plex section ids to check

    Raises:
        ValueError: If a guid is held by more than one track. The message names up to DUPLICATE_GUID_LIMIT guids,
            each with its track rows.
    """
    rows = connection.execute(
        f"SELECT library_section_id, guid, GROUP_CONCAT(id) FROM metadata_items "
        f"WHERE metadata_type = ? AND library_section_id IN ({marks(sections)}) "
        f"GROUP BY library_section_id, guid HAVING COUNT(*) > 1 ORDER BY library_section_id, guid LIMIT ?",
        (TRACK_TYPE, *sections, DUPLICATE_GUID_LIMIT),
    ).fetchall()
    if rows:
        listed = "; ".join(f"{guid} (tracks {ids})" for _, guid, ids in rows)
        raise ValueError(
            f"At least {len(rows)} track guid(s) are held by more than one track (the first {DUPLICATE_GUID_LIMIT} "
            f"are listed): {listed}"
        )


def separate_albums(
    connection: sqlite3.Connection, separations: list[Separation], progress: Optional[Callable[[int], None]] = None
) -> None:
    """Carry out the separations in one transaction. The numbers of the new rows are written into the records.

    After the last move, no two tracks of a section may have the same guid. A clash while the moves run is allowed,
    because it ends when the other track moves too.

    Args:
        connection: A connection to the library database
        separations: The result of plan_separations for each selected section
        progress: A function that is called with 1 after each separation (default: none)

    Raises:
        Exception: Any error, also two tracks with the same guid at the end, rolls the transaction back and is
            raised again
    """
    connection.execute("BEGIN")
    try:
        created: dict[tuple, int] = {}
        for separation in separations:
            if not separation.new_row:
                # One new row for each folder of a group: the first folder to need it makes it.
                group_key = (separation.section, separation.artist, separation.title, separation.folder)
                if group_key not in created:
                    created[group_key] = create_album_row(connection, separation.old_row)
                    separation.created = True
                separation.new_row = created[group_key]
            for track_id in separation.tracks or []:
                move_track(connection, track_id, separation.new_row)
            logger.debug(
                f"Folder {separation.folder}: {len(separation.tracks or [])} track(s) "
                f"from row {separation.old_row} to row {separation.new_row}"
            )
            if progress is not None:
                progress(1)
        check_unique_track_guids(connection, sorted({separation.section for separation in separations}))
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise

################################################################################
### Checks
################################################################################

def check_edited_database(
    path: Path, sections: dict[str, int], expected_counts: dict[tuple[int, int], int]
) -> list[str]:
    """Check a library database that was edited, or that the test server finished.

    The checks: every row of the selected sections holds one album folder and at least one
    track, every track has an album row of its own section, the eight triggers exist, the
    count of rows of each section and type is the expected one, and check_database passes.

    Args:
        path: The file to check
        sections: The Plex section id of each selected library
        expected_counts: The expected number of rows for each (section id, metadata type)

    Returns:
        The problems found. An empty list means that every check passed.
    """
    problems: list[str] = []
    connection = open_writable_database(path)
    try:
        mixed = 0
        for library, section in sections.items():
            for row_id, row in read_album_rows(connection, section, library).items():
                if not row["folders"]:
                    problems.append(f"Album row {row_id} has no track")
                elif len(row["folders"]) > 1:
                    mixed += 1
        if mixed:
            problems.append(f"{mixed} album row(s) hold more than one album folder")
        orphans = connection.execute(
            "SELECT COUNT(*) FROM metadata_items t LEFT JOIN metadata_items a ON a.id = t.parent_id "
            "WHERE t.metadata_type = ? AND (a.id IS NULL OR a.metadata_type <> ? "
            "OR a.library_section_id <> t.library_section_id)",
            (TRACK_TYPE, ALBUM_TYPE),
        ).fetchone()[0]
        if orphans:
            problems.append(f"{orphans} track(s) have no album row of their own section")
        triggers = connection.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger'").fetchone()[0]
        if triggers != TRIGGER_COUNT:
            problems.append(f"The database has {triggers} triggers, and {TRIGGER_COUNT} are expected")
        found = count_rows(connection)
        # Some rows (for example collections) have no section, so the section can be None.
        for key in sorted(set(expected_counts) | set(found), key=lambda key: (key[0] is not None, key[0] or 0, key[1])):
            if found.get(key, 0) != expected_counts.get(key, 0):
                problems.append(
                    f"Section {key[0]} type {key[1]}: {found.get(key, 0)} rows, expected {expected_counts.get(key, 0)}"
                )
    finally:
        connection.close()
    if not check_database(path):
        problems.append("The file failed check_database")
    return problems

################################################################################
### Delete the play state of the music and the rows without an item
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

    def media(self) -> int:
        """The number of rows of the three media tables."""
        return self.media_items + self.media_parts + self.media_streams

    def total(self) -> int:
        """The number of rows of all tables."""
        return (
            self.settings + self.views + self.play_queue_items + self.play_queues + self.taggings + self.media()
            + self.blobs
        )


@dataclass
class Measure:
    """The state of a library database before the delete step, for the checks afterward.

    Attributes:
        totals: The number of rows of each table of DELETE_TABLES
        deletable: The rows that the step must delete (the blobs are counted in the blobs database)
        views_elsewhere: Rows of metadata_item_views that are not of the music sections
        settings_elsewhere: Rows of metadata_item_settings that match an item of another library
        live_streams: Rows of media_streams that lead to an item
    """

    totals: dict[str, int]
    deletable: Deletions
    views_elsewhere: int
    settings_elsewhere: int
    live_streams: int


def marks(values: list[int]) -> str:
    """Give the placeholders of a list of values for an IN clause."""
    return ", ".join("?" for _ in values)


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
    """Give the WHERE clause of each delete statement, with a placeholder for each music section.

    Args:
        music: The Plex section ids of the music libraries (the clauses need the list once for each IN)

    Returns:
        The clauses by table. The play queues have none: they go when no item is left.
    """
    section_marks = marks(music)
    return {
        "metadata_item_settings": (
            f"guid LIKE '{GUID_PATTERN}' AND (NOT EXISTS (SELECT 1 FROM metadata_items m "
            f"WHERE m.guid = metadata_item_settings.guid) OR guid IN (SELECT guid FROM metadata_items "
            f"WHERE library_section_id IN ({section_marks})))"
        ),
        "metadata_item_views": f"library_section_id IN ({section_marks})",
        "play_queue_items": (
            f"metadata_item_id IS NOT NULL AND (NOT EXISTS (SELECT 1 FROM metadata_items m "
            f"WHERE m.id = play_queue_items.metadata_item_id) OR metadata_item_id IN (SELECT id FROM metadata_items "
            f"WHERE library_section_id IN ({section_marks})))"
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


def clause_parameters(table: str, music: list[int]) -> tuple:
    """Give the values of the placeholders in the WHERE clause of a table."""
    count = {"metadata_item_settings": 1, "metadata_item_views": 1, "play_queue_items": 1}.get(table, 0)
    return tuple(music) * count


def count_deletions(connection: sqlite3.Connection, music: list[int]) -> Deletions:
    """Count the rows that the delete step deletes, without a change (the dry run and the checks).

    Args:
        connection: A connection to the library database
        music: The Plex section ids of the music libraries

    Returns:
        The counts. The blobs are not counted here (count_orphan_blobs).
    """
    clauses = where_clauses(music)
    counts = {
        table: connection.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {clause}", clause_parameters(table, music)
        ).fetchone()[0]
        for table, clause in clauses.items()
    }
    # A queue id of play_queue_items can have no row in play_queues, so count the queues from their own table.
    emptied = connection.execute(
        f"SELECT COUNT(*) FROM play_queues WHERE id IN (SELECT play_queue_id FROM play_queue_items WHERE {clauses['play_queue_items']}) "
        f"AND id NOT IN (SELECT play_queue_id FROM play_queue_items WHERE NOT ({clauses['play_queue_items']}) "
        "AND play_queue_id IS NOT NULL)",
        tuple(music) * 2,
    ).fetchone()[0]
    return Deletions(
        counts["metadata_item_settings"], counts["metadata_item_views"], counts["play_queue_items"], emptied,
        counts["taggings"], counts["media_items"], counts["media_parts"], counts["media_streams"],
    )


def measure(connection: sqlite3.Connection, music: list[int]) -> Measure:
    """Measure a library database before the delete step.

    Args:
        connection: A connection to the library database
        music: The Plex section ids of the music libraries

    Returns:
        The totals, the rows to delete, and the counts of the rows that must stay
    """
    totals = {table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in DELETE_TABLES}
    views_elsewhere = connection.execute(
        f"SELECT COUNT(*) FROM metadata_item_views WHERE library_section_id IS NULL OR library_section_id NOT IN ({marks(music)})",
        tuple(music),
    ).fetchone()[0]
    settings_elsewhere = connection.execute(
        "SELECT COUNT(*) FROM metadata_item_settings s WHERE EXISTS (SELECT 1 FROM metadata_items m WHERE m.guid = s.guid "
        f"AND (m.library_section_id IS NULL OR m.library_section_id NOT IN ({marks(music)})))",
        tuple(music),
    ).fetchone()[0]
    live_streams = connection.execute(
        f"SELECT COUNT(*) FROM media_streams WHERE {live_item('media_streams.media_item_id')} "
        f"AND {live_part('media_streams.media_part_id')}"
    ).fetchone()[0]
    return Measure(totals, count_deletions(connection, music), views_elsewhere, settings_elsewhere, live_streams)


def delete_rows(
    connection: sqlite3.Connection, music: list[int], progress: Optional[Callable[[int], None]] = None
) -> Deletions:
    """Delete the play state of the music and the rows without an item, in one transaction.

    The order: the play state (settings, then views), the play queue items and the queues that are left without
    an item, the taggings, then the media rows (items, parts, streams). No trigger is on these tables (tested).

    Args:
        connection: A connection to the library database, in autocommit mode (open_writable_database)
        music: The Plex section ids of the music libraries
        progress: A function that is called with 1 after each of the DELETE_STATEMENTS statements (default: none)

    Returns:
        The number of rows deleted from each table. The blobs are not deleted here (delete_orphan_blobs).

    Raises:
        Exception: Any error rolls the transaction back and is raised again
    """
    clauses = where_clauses(music)
    deleted = Deletions()

    def tick() -> None:
        if progress is not None:
            progress(1)

    connection.execute("BEGIN")
    try:
        deleted.settings = connection.execute(
            f"DELETE FROM metadata_item_settings WHERE {clauses['metadata_item_settings']}", tuple(music)
        ).rowcount
        tick()
        deleted.views = connection.execute(
            f"DELETE FROM metadata_item_views WHERE {clauses['metadata_item_views']}", tuple(music)
        ).rowcount
        tick()
        queues = [
            row[0] for row in connection.execute(
                f"SELECT DISTINCT play_queue_id FROM play_queue_items WHERE {clauses['play_queue_items']} "
                "AND play_queue_id IS NOT NULL",
                tuple(music),
            )
        ]
        deleted.play_queue_items = connection.execute(
            f"DELETE FROM play_queue_items WHERE {clauses['play_queue_items']}", tuple(music)
        ).rowcount
        tick()
        for start in range(0, len(queues), 500):
            batch = queues[start:start + 500]
            deleted.play_queues += connection.execute(
                f"DELETE FROM play_queues WHERE id IN ({marks(batch)}) "
                "AND id NOT IN (SELECT play_queue_id FROM play_queue_items WHERE play_queue_id IS NOT NULL)",
                tuple(batch),
            ).rowcount
        tick()
        for table, field in (
            ("taggings", "taggings"), ("media_items", "media_items"), ("media_parts", "media_parts"),
            ("media_streams", "media_streams"),
        ):
            setattr(deleted, field, connection.execute(f"DELETE FROM {table} WHERE {clauses[table]}").rowcount)
            tick()
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    return deleted


def check_deletions(
    connection: sqlite3.Connection, music: list[int], before: Measure, deleted: Deletions,
    progress: Optional[Callable[[int], None]] = None,
) -> list[str]:
    """Check a library database after the delete step.

    The checks: the rows that were deleted are the rows that were counted, no row of the kinds is left,
    every table has the rows that must stay (its total before, less the rows deleted), and the play state
    of the other libraries and the media streams of the items are as many as before.

    Args:
        connection: A connection to the edited library database
        music: The Plex section ids of the music libraries
        before: The measure of the same database before the step
        deleted: What delete_rows returned
        progress: A function that is called with 1 after each of the DELETION_CHECKS parts of the check
            (default: none)

    Returns:
        The problems found. An empty list means that every check passed.
    """
    problems: list[str] = []

    def tick() -> None:
        if progress is not None:
            progress(1)

    for field in ("settings", "views", "play_queue_items", "taggings", "media_items", "media_parts", "media_streams"):
        if getattr(deleted, field) != getattr(before.deletable, field):
            problems.append(f"{field}: {getattr(deleted, field)} rows were deleted, and {getattr(before.deletable, field)} were counted")
    tick()
    left = count_deletions(connection, music)
    for field in ("settings", "views", "play_queue_items", "taggings", "media_items", "media_parts", "media_streams"):
        if getattr(left, field):
            problems.append(f"{getattr(left, field)} row(s) of {field} are left that must be deleted")
    tick()
    after = measure(connection, music)
    expected = {
        "metadata_item_settings": before.totals["metadata_item_settings"] - deleted.settings,
        "metadata_item_views": before.totals["metadata_item_views"] - deleted.views,
        "play_queue_items": before.totals["play_queue_items"] - deleted.play_queue_items,
        "play_queues": before.totals["play_queues"] - deleted.play_queues,
        "taggings": before.totals["taggings"] - deleted.taggings,
        "media_items": before.totals["media_items"] - deleted.media_items,
        "media_parts": before.totals["media_parts"] - deleted.media_parts,
        "media_streams": before.totals["media_streams"] - deleted.media_streams,
    }
    for table, count in expected.items():
        if after.totals[table] != count:
            problems.append(f"{table}: {after.totals[table]} rows, expected {count}")
    tick()
    if after.views_elsewhere != before.views_elsewhere:
        problems.append(f"The plays of other libraries changed: {after.views_elsewhere}, expected {before.views_elsewhere}")
    if after.settings_elsewhere != before.settings_elsewhere:
        problems.append(f"The play state of other libraries changed: {after.settings_elsewhere}, expected {before.settings_elsewhere}")
    if after.live_streams != before.live_streams or after.totals["media_streams"] != before.live_streams:
        problems.append(f"media_streams: {after.totals['media_streams']} rows, expected {before.live_streams}")
    tick()
    return problems


def attach_library(connection: sqlite3.Connection, library_path: Path, read_only: bool = False) -> None:
    """Attach a library database to a connection of the blobs database, as the schema l.

    Args:
        connection: A connection to the blobs database. For read_only it must be opened with uri=True.
        library_path: The library database (a copy, never a production file)
        read_only: True to attach it as immutable and read-only, so that no -wal or -shm file is made
    """
    target = f"file:{library_path.resolve()}?mode=ro&immutable=1" if read_only else str(library_path)
    connection.execute("ATTACH DATABASE ? AS l", (target,))


def count_views_by_section(connection: sqlite3.Connection, music: list[int]) -> dict[int, int]:
    """Count the rows of metadata_item_views of each music section.

    Args:
        connection: A connection to the library database
        music: The Plex section ids of the music libraries

    Returns:
        The count of each section id (a section without a row has 0)
    """
    found = dict(
        connection.execute(
            f"SELECT library_section_id, COUNT(*) FROM metadata_item_views WHERE library_section_id IN ({marks(music)}) "
            "GROUP BY library_section_id",
            tuple(music),
        ).fetchall()
    )
    return {section: found.get(section, 0) for section in music}


def count_orphan_blobs_in_copies(blobs_path: Path, library_path: Path, edited: bool = False) -> int:
    """Count the blobs that the delete step would delete, from two copies, without a change.

    Args:
        blobs_path: The copy of the blobs database
        library_path: The copy of the library database
        edited: True when the library copy is the one that the delete step has edited (see count_orphan_blobs);
            False for the copy before the step (the dry run)

    Returns:
        The number of blobs of media streams that lead to no item
    """
    connection = sqlite3.connect(f"file:{blobs_path.resolve()}?mode=ro&immutable=1", uri=True)
    try:
        attach_library(connection, library_path, read_only=True)
        return count_orphan_blobs(connection, edited=edited)
    finally:
        connection.close()


def count_orphan_blobs(connection: sqlite3.Connection, edited: bool) -> int:
    """Count the blobs of media streams that do not exist.

    Args:
        connection: A connection to the blobs database with the library database attached (attach_library)
        edited: True when the library database is the one that the delete step has edited, so a stream is
            there or not. False for the copy before the step (the dry run): a stream counts as missing when
            it leads to no item (the step deletes it).

    Returns:
        The number of blobs
    """
    stream = "EXISTS (SELECT 1 FROM l.media_streams s WHERE s.id = blobs.linked_id)" if edited else live_stream("blobs.linked_id", "l.")
    return connection.execute(
        f"SELECT COUNT(*) FROM blobs WHERE linked_type = 'media_stream' AND NOT {stream}"
    ).fetchone()[0]


def delete_orphan_blobs(connection: sqlite3.Connection, progress: Optional[Callable[[int], None]] = None) -> int:
    """Delete the blobs of media streams that do not exist, in one transaction.

    The rows are found first, then deleted by id in batches, so that a progress bar can follow the work.

    Args:
        connection: A connection to the blobs database with the edited library database attached
        progress: A function that is called with the number of rows of each batch after it is deleted
            (default: none)

    Returns:
        The number of rows deleted

    Raises:
        Exception: Any error rolls the transaction back and is raised again
    """
    connection.execute("BEGIN")
    try:
        ids = [
            row[0] for row in connection.execute(
                "SELECT id FROM blobs WHERE linked_type = 'media_stream' "
                "AND NOT EXISTS (SELECT 1 FROM l.media_streams s WHERE s.id = blobs.linked_id)"
            )
        ]
        deleted = 0
        for start in range(0, len(ids), BLOB_BATCH):
            batch = ids[start:start + BLOB_BATCH]
            count = connection.execute(f"DELETE FROM blobs WHERE id IN ({marks(batch)})", tuple(batch)).rowcount
            deleted += count
            if progress is not None:
                progress(count)
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    return deleted


def edit_blobs(
    blobs_path: Path, library_path: Path, progress: Optional[Callable[[int], None]] = None
) -> tuple[int, list[str]]:
    """Delete the blobs of media streams that do not exist, and check the blobs database.

    The checks: every blob that was deleted was one that was counted, none is left, and every other
    row of the blobs database is still there.

    Args:
        blobs_path: The copy of the blobs database to edit
        library_path: The edited copy of the library database (the delete step is done)
        progress: A function that is called with the number of rows of each batch that is deleted (default: none)

    Returns:
        The number of blobs deleted, and the problems found (an empty list means that every check passed)
    """
    problems: list[str] = []
    connection = open_writable_database(blobs_path)
    try:
        attach_library(connection, library_path)
        total_before = connection.execute("SELECT COUNT(*) FROM blobs").fetchone()[0]
        counted = count_orphan_blobs(connection, edited=True)
        deleted = delete_orphan_blobs(connection, progress)
        if deleted != counted:
            problems.append(f"blobs: {deleted} rows were deleted, and {counted} were counted")
        left = count_orphan_blobs(connection, edited=True)
        if left:
            problems.append(f"{left} blob(s) of media streams that do not exist are left")
        total_after = connection.execute("SELECT COUNT(*) FROM blobs").fetchone()[0]
        if total_after != total_before - deleted:
            problems.append(f"blobs: {total_after} rows, expected {total_before - deleted}")
    finally:
        connection.close()
    return deleted, problems


def check_no_leftovers(
    library_path: Path, blobs_path: Path, music: list[int], progress: Optional[Callable[[int], None]] = None
) -> list[str]:
    """Check that a finished pair of databases has no play state of the music and no row without an item.

    Args:
        library_path: The library database
        blobs_path: The blobs database
        music: The Plex section ids of the music libraries
        progress: A function that is called with 1 after each of the LEFTOVER_CHECKS checks (the library database,
            then the blobs database). Default: none.

    Returns:
        The problems found. An empty list means that every check passed.
    """
    problems: list[str] = []
    connection = open_writable_database(library_path)
    try:
        left = count_deletions(connection, music)
    finally:
        connection.close()
    for field in ("settings", "views", "play_queue_items", "taggings", "media_items", "media_parts", "media_streams"):
        if getattr(left, field):
            problems.append(f"{getattr(left, field)} row(s) of {field} are left that must be deleted")
    if progress is not None:
        progress(1)
    blobs = count_orphan_blobs_in_copies(blobs_path, library_path)
    if progress is not None:
        progress(1)
    if blobs:
        problems.append(f"{blobs} blob(s) of media streams that do not exist are left")
    return problems
