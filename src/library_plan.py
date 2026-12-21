#!/usr/bin/env python
################################################################################
### library_plan.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The repair of one Plex music library in place. From the rows that Plex holds
### and the catalog, it works out the rows that the library must have: one artist
### row for each artist name, one album row for each album folder, and every
### value from the tags. It keeps an existing row where one fits, makes a new row
### where none does, and deletes the rows that are left empty. The plan is written
### to a plan database, and the SQL in this module applies it with the SQLite of
### Plex (plex_sqlite.py), which keeps the search index and the sorted indexes of
### Plex right.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import calendar
import collections
import hashlib
import logging
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

# Local imports
import library_compare as lc
from plex_api import ALBUM_TYPE, ARTIST_TYPE, TRACK_TYPE
from plex_data import CatalogTrack

################################################################################
### Constants
################################################################################

# The number that Plex writes into user_fields (lockedFields=a|b|...) for the lock of each field, by the name of
# the field in the API (tested on an artist, an album, and a track: docs/plex-access.md, section 2, item 8).
LOCK_CODES = {
    "title": 1, "titleSort": 2, "originalTitle": 3, "studio": 4, "rating": 5, "tagline": 6, "summary": 7,
    "contentRating": 8, "thumb": 9, "art": 10, "banner": 11, "theme": 12, "originallyAvailableAt": 13, "year": 14,
    "genre": 15, "collection": 16, "country": 24, "index": 25, "absoluteIndex": 27, "label": 29,
    "audienceRating": 30, "clearLogo": 36, "squareArt": 39, "mood": 300, "style": 301, "format": 302,
    "subformat": 303, "similar": 305, "parentIndex": 1054,
}
LOCK_NAMES = {code: name for name, code in LOCK_CODES.items()}

# The fields that the repair sets from the catalog, by item type. With --locks on each of them is locked, and so is
# every field that must be empty (library_compare.EMPTY_FIELDS).
SET_FIELDS = {
    ARTIST_TYPE: ["title", "titleSort", "genre"],
    ALBUM_TYPE: ["title", "titleSort", "originallyAvailableAt", "year", "genre"],
    TRACK_TYPE: [
        "title", "titleSort", "originalTitle", "originallyAvailableAt", "year", "genre", "index", "absoluteIndex",
    ],
}
LOCKED_FIELDS_PREFIX = "lockedFields="

# The columns of metadata_items that the plan sets, by item type. The title columns fire the triggers of the search
# index, so they are written by a statement of their own and only for the rows where they change.
TITLE_COLUMNS = ["title", "title_sort", "original_title"]
VALUE_COLUMNS = {
    ARTIST_TYPE: ["guid", "hash", "user_fields", "tags_genre"],
    ALBUM_TYPE: [
        "parent_id", "guid", "hash", "year", "originally_available_at", "user_fields", "tags_genre",
    ],
    TRACK_TYPE: [
        "parent_id", "guid", "hash", "index", "absolute_index", "year", "originally_available_at", "user_fields",
        "tags_genre",
    ],
}
PLAN_COLUMNS = ["parent_id", "guid", "hash", "index", "absolute_index", "year", "originally_available_at",
                "user_fields", "tags_genre"]

# The guids of the items of a music library with the agent com.plexapp.agents.none (docs/plex-schema.md, 4.2).
ITEM_GUID = "com.plexapp.agents.none://{row_id}?lang={language}"
TRACK_GUID = "com.plexapp.agents.none://{album_id}/{disc}/{index}?lang={language}"

logger = logging.getLogger(__name__)

################################################################################
### Values
################################################################################

def year_seconds(year: int) -> int:
    """Give January 1 of a year, 00:00 UTC, as seconds since 1970 (negative before 1970), as Plex stores a date.

    Args:
        year: The year

    Returns:
        The seconds
    """
    return calendar.timegm((year, 1, 1, 0, 0, 0))


def item_hash(guid: str) -> str:
    """Give the hash of an item, which Plex makes from its guid (tested on 20,938 rows: docs/plex-schema.md, 4.2).

    Args:
        guid: The guid

    Returns:
        The SHA-1 of the guid, as 40 hexadecimal digits
    """
    return hashlib.sha1(guid.encode("utf-8")).hexdigest()


def parse_locks(user_fields: str) -> set[int]:
    """Read the lock numbers of an item from its user_fields text.

    Args:
        user_fields: For example "lockedFields=1|2|15", an empty text, or "lockedFields="

    Returns:
        The lock numbers. A text without locks gives an empty set.

    Raises:
        ValueError: If the text holds anything other than the list of locks (it is never seen, so it is not guessed)
    """
    text = user_fields or ""
    if not text or text == LOCKED_FIELDS_PREFIX:
        return set()
    if not text.startswith(LOCKED_FIELDS_PREFIX) or "&" in text:
        raise ValueError(f"user_fields holds more than a list of locks: {text!r}")
    return {int(part) for part in text[len(LOCKED_FIELDS_PREFIX):].split("|") if part}


def wanted_locks(item_type: int, lock_fields: bool) -> set[int]:
    """Give the lock numbers that an item of a type must hold.

    Args:
        item_type: 8, 9, or 10
        lock_fields: True for --locks on, False for --locks off (no lock)

    Returns:
        The lock numbers
    """
    if not lock_fields:
        return set()
    return {LOCK_CODES[name] for name in [*SET_FIELDS[item_type], *lc.EMPTY_FIELDS]}


def locks_text(codes: set[int]) -> str:
    """Write lock numbers as the user_fields text that the API writes (the numbers in order).

    Args:
        codes: The lock numbers

    Returns:
        "lockedFields=1|2|..." or an empty text for no lock
    """
    return f"{LOCKED_FIELDS_PREFIX}{'|'.join(str(code) for code in sorted(codes))}" if codes else ""

################################################################################
### The plan
################################################################################

@dataclass
class RowPlan:
    """The values that one artist, album, or track row must hold.

    Attributes:
        row_id: The row id (a new row gets the next free id)
        item_type: 8, 9, or 10
        new: True for a row that the repair makes
        titles: The title columns (title, title_sort, original_title for a track)
        values: The other planned columns (PLAN_COLUMNS for the type)
        genres: The genres, in order
        added_at: The time of addition of a new row (the earliest of its children)
        where: A readable place, for the log and the report
    """

    row_id: int
    item_type: int
    new: bool
    titles: dict[str, Optional[str]]
    values: dict[str, object]
    genres: list[str]
    added_at: Optional[int] = None
    where: str = ""


@dataclass
class RepairPlan:
    """The repair of one library section.

    Attributes:
        section: The Plex section id
        library: "lossless" or "lossy"
        language: The language of the section, which is part of every guid
        lock_fields: The choice of --locks
        rows: The plan of every row that the catalog defines, by row id
        new_ids: The ids of the rows that the repair makes, artists first, then albums
        title_changes: The rows whose title columns change (they fire the triggers of the search index)
        name_changes: The existing rows whose title alone changes (the name of an artist, the title of an album or a
            track), for the report
        value_changes: The rows whose other columns change, with the names of the columns
        genre_changes: The rows whose genres change
        deletes: The album and artist rows that are left without a child and are deleted, and the extra track
            rows of a file that Plex holds twice
        moved_tracks: The tracks that get another album row
        kept_rows: The rows that hold a track that the catalog does not define (they are not changed)
        findings: The differences between the files, the catalog, and Plex that the repair does not change
    """

    section: int
    library: str
    language: str
    lock_fields: bool
    rows: dict[int, RowPlan] = field(default_factory=dict)
    new_ids: list[int] = field(default_factory=list)
    title_changes: set[int] = field(default_factory=set)
    name_changes: set[int] = field(default_factory=set)
    value_changes: dict[int, list[str]] = field(default_factory=dict)
    genre_changes: set[int] = field(default_factory=set)
    deletes: list[int] = field(default_factory=list)
    moved_tracks: int = 0
    kept_rows: set[int] = field(default_factory=set)
    findings: lc.Findings = field(default_factory=lc.Findings)

    def is_empty(self) -> bool:
        """Say whether the plan changes nothing (the second plan after a repair must be empty)."""
        return not (self.new_ids or self.title_changes or self.value_changes or self.genre_changes or self.deletes)

    def counts(self) -> dict[str, int]:
        """Count the changes of the plan by kind, for the report.

        Returns:
            The count of each kind, in the order of the report
        """
        new_types = collections.Counter(self.rows[row_id].item_type for row_id in self.new_ids)
        counted: dict[str, int] = {
            "new_artist": new_types[ARTIST_TYPE],
            "new_album": new_types[ALBUM_TYPE],
            "move_track": self.moved_tracks,
            "delete_row": len(self.deletes),
        }
        names = {ARTIST_TYPE: "artist", ALBUM_TYPE: "album", TRACK_TYPE: "track"}
        for row_id in sorted(self.title_changes | set(self.value_changes) | self.genre_changes):
            row = self.rows[row_id]
            if row.new:
                continue
            kind = names[row.item_type]
            for column in self.value_changes.get(row_id, []):
                counted[f"{kind}_{column}"] = counted.get(f"{kind}_{column}", 0) + 1
            if row_id in self.title_changes:
                counted[f"{kind}_titles"] = counted.get(f"{kind}_titles", 0) + 1
            if row_id in self.genre_changes:
                counted[f"{kind}_genres"] = counted.get(f"{kind}_genres", 0) + 1
        return counted

    def summary_counts(self, deleted_types: dict[int, int]) -> dict[str, int]:
        """Count the changes that a human reviews, for the report (every kind, also when its count is 0).

        Args:
            deleted_types: The item type of each deleted row

        Returns:
            The count of each kind, in the order of the report
        """
        existing = {row_id: row for row_id, row in self.rows.items() if not row.new}
        new_types = collections.Counter(self.rows[row_id].item_type for row_id in self.new_ids)
        deleted = collections.Counter(deleted_types[row_id] for row_id in self.deletes)

        def count_rows(item_type: int, changed: Callable[[int], bool]) -> int:
            return sum(1 for row_id, row in existing.items() if row.item_type == item_type and changed(row_id))

        def column_changed(*columns: str) -> Callable[[int], bool]:
            return lambda row_id: any(column in self.value_changes.get(row_id, []) for column in columns)

        return {
            "new_artist": new_types[ARTIST_TYPE],
            "new_album": new_types[ALBUM_TYPE],
            "merged_artist": deleted[ARTIST_TYPE],
            "merged_album": deleted[ALBUM_TYPE],
            "move_track": self.moved_tracks,
            "artist_name": count_rows(ARTIST_TYPE, self.name_changes.__contains__),
            "artist_genre": count_rows(ARTIST_TYPE, self.genre_changes.__contains__),
            "album_title": count_rows(ALBUM_TYPE, self.name_changes.__contains__),
            "album_date": count_rows(ALBUM_TYPE, column_changed("year", "originally_available_at")),
            "album_genre": count_rows(ALBUM_TYPE, self.genre_changes.__contains__),
            "track_title": count_rows(TRACK_TYPE, self.name_changes.__contains__),
            "track_number": count_rows(TRACK_TYPE, column_changed("index")),
            "track_disc": count_rows(TRACK_TYPE, column_changed("absolute_index")),
        }


def choose_rows(
    wanted: dict[object, collections.Counter], free_rows: set[int]
) -> tuple[dict[object, int], list[object]]:
    """Give each wanted thing (an album folder, an artist name) the existing row that holds most of it.

    A row goes to one thing only. The pairs are taken by their weight, the largest first, and a tie goes to the
    lowest row id, so the result does not depend on the order of the input.

    Args:
        wanted: For each thing, the weight of each existing row (for example the number of its tracks in the row)
        free_rows: The rows that may be chosen

    Returns:
        The row of each thing that has one, and the things that get a new row (in the order of the input)
    """
    pairs = sorted(
        ((weight, row_id, key) for key, weights in wanted.items() for row_id, weight in weights.items() if row_id in free_rows),
        key=lambda pair: (-pair[0], pair[1]),
    )
    chosen: dict[object, int] = {}
    taken: set[int] = set()
    for _, row_id, key in pairs:
        if key in chosen or row_id in taken:
            continue
        chosen[key] = row_id
        taken.add(row_id)
    return chosen, [key for key in wanted if key not in chosen]


def plan_repair(
    snapshot: lc.Snapshot, expected: lc.Expected, language: str, next_id: int, lock_fields: bool,
) -> RepairPlan:
    """Plan the repair of one library section from the rows of Plex and the catalog.

    Every catalog track has a Plex track (the scan step makes sure of it, and a track that is still missing is a
    finding). The plan keeps every track row. It gives each album folder one album row and each artist name one
    artist row: the existing row that holds most of its tracks, or a new row. Then it sets every value from the
    catalog, and deletes the album and artist rows that are left without a child. A row that holds a track that
    the catalog does not define (a file that is not in the catalog, or a skipped track) keeps that track and is
    otherwise left as it is.

    Args:
        snapshot: The rows of the section (library_compare.read_snapshot_from_database)
        expected: The values of the catalog (library_compare.build_expected)
        language: The language of the section (the guids end with ?lang=<language>)
        next_id: The first free row id of metadata_items (the counter of sqlite_sequence plus one, or more)
        lock_fields: True to lock every field that is set or cleared, False to unlock every field

    Returns:
        The plan
    """
    plan = RepairPlan(snapshot.section, expected.library, language, lock_fields)
    artists = {item.row_id: item for item in snapshot.of_type(ARTIST_TYPE)}
    albums = {item.row_id: item for item in snapshot.of_type(ALBUM_TYPE)}
    tracks = snapshot.of_type(TRACK_TYPE)

    # The tracks of the catalog. A file that Plex holds twice keeps the row with the lowest id.
    matched: dict[str, lc.PlexItem] = {}
    for track in tracks:
        if track.path in expected.tracks:
            if track.path in matched:
                plan.deletes.append(track.row_id)
                plan.findings.add("duplicate_track", "track", track.path, f"row {track.row_id}", "deleted")
                continue
            matched[track.path] = track
        else:
            # A track that the catalog does not define stays in its row, and the row is kept.
            reason = expected.skipped.get(track.path, "not in the catalog")
            plan.findings.add("missing_track", "track", track.path or track.title, "in Plex", reason)
            plan.kept_rows.add(track.parent_id)
    for path in expected.tracks:
        if path not in matched:
            plan.findings.add("missing_track", "track", path, "not in Plex", "in the catalog")
    for path, reason in expected.skipped.items():
        plan.findings.add("skipped_track", "track", path, reason, "not changed")
    kept_albums = {row_id for row_id in plan.kept_rows if row_id in albums}
    kept_artists = {albums[row_id].parent_id for row_id in kept_albums}
    plan.kept_rows = kept_albums | kept_artists

    # One album row for each album folder: the row that holds most of its tracks.
    folder_weights: dict[tuple[str, str], collections.Counter] = {}
    for key, album in expected.albums.items():
        weights: collections.Counter = collections.Counter()
        for catalog_track in album.tracks:
            track = matched.get(catalog_track.path)
            if track is not None and track.parent_id in albums:
                weights[track.parent_id] += 1
        folder_weights[key] = weights
    album_of_folder, new_folders = choose_rows(folder_weights, set(albums) - kept_albums)

    # One artist row for each name: the row that holds most of the tracks of the chosen album rows.
    name_weights: dict[str, collections.Counter] = {name: collections.Counter() for name in expected.artists}
    for key, row_id in album_of_folder.items():
        parent = albums[row_id].parent_id
        if parent in artists:
            name_weights[key[0]][parent] += folder_weights[key][row_id]
    artist_of_name, new_names = choose_rows(name_weights, set(artists) - kept_artists)

    # The ids of the new rows: artists first, then albums.
    for name in new_names:
        artist_of_name[name] = next_id
        plan.new_ids.append(next_id)
        next_id += 1
    for key in new_folders:
        album_of_folder[key] = next_id
        plan.new_ids.append(next_id)
        next_id += 1
    new_ids = set(plan.new_ids)

    wanted_track_locks = locks_text(wanted_locks(TRACK_TYPE, lock_fields))
    wanted_album_locks = locks_text(wanted_locks(ALBUM_TYPE, lock_fields))
    wanted_artist_locks = locks_text(wanted_locks(ARTIST_TYPE, lock_fields))

    # Artists.
    for name, row_id in artist_of_name.items():
        guid = ITEM_GUID.format(row_id=row_id, language=language)
        genres = expected.artists[name]
        plan.rows[row_id] = RowPlan(
            row_id, ARTIST_TYPE, row_id in new_ids, {"title": name, "title_sort": name},
            {"guid": guid, "hash": item_hash(guid), "user_fields": wanted_artist_locks, "tags_genre": "|".join(genres)},
            list(genres), where=name,
        )
    # Albums and their tracks.
    for key, album in expected.albums.items():
        row_id = album_of_folder[key]
        guid = ITEM_GUID.format(row_id=row_id, language=language)
        year = int(album.date[:4])
        plan.rows[row_id] = RowPlan(
            row_id, ALBUM_TYPE, row_id in new_ids, {"title": album.title, "title_sort": album.title},
            {
                "parent_id": artist_of_name[album.artist_row], "guid": guid, "hash": item_hash(guid), "year": year,
                "originally_available_at": year_seconds(year), "user_fields": wanted_album_locks,
                "tags_genre": "|".join(album.genres),
            },
            list(album.genres), where=f"{album.artist_row} / {album.folder}",
        )
        added: list[int] = []
        for catalog_track in album.tracks:
            track = matched.get(catalog_track.path)
            if track is None:
                continue
            plan.rows[track.row_id] = plan_track(track, catalog_track, row_id, language, wanted_track_locks)
            if track.parent_id != row_id:
                plan.moved_tracks += 1
            if track.added_at is not None:
                added.append(track.added_at)
        plan.rows[row_id].added_at = min(added) if added else None
    for name, row_id in artist_of_name.items():
        if row_id in new_ids:
            children = [plan.rows[album_id].added_at for album_id in album_of_folder.values()
                        if plan.rows[album_id].values["parent_id"] == row_id and plan.rows[album_id].added_at is not None]
            plan.rows[row_id].added_at = min(children) if children else None

    # The rows that are left without a child.
    chosen = set(album_of_folder.values()) | set(artist_of_name.values())
    plan.deletes.extend(sorted(row_id for row_id in albums if row_id not in chosen and row_id not in kept_albums))
    plan.deletes.extend(sorted(row_id for row_id in artists if row_id not in chosen and row_id not in kept_artists))

    find_changes(plan, snapshot)
    return plan


def plan_track(
    track: lc.PlexItem, catalog_track: CatalogTrack, album_id: int, language: str, user_fields: str
) -> RowPlan:
    """Give the values of one track row.

    Args:
        track: The Plex track
        catalog_track: Its catalog track
        album_id: The row id of its album row
        language: The language of the section
        user_fields: The locks text of a track

    Returns:
        The plan of the row
    """
    disc = catalog_track.disc_position
    index = catalog_track.track_position
    guid = TRACK_GUID.format(album_id=album_id, disc=-1 if disc is None else disc, index=index, language=language)
    genres = lc.track_genres(catalog_track)
    return RowPlan(
        track.row_id, TRACK_TYPE, False,
        {"title": catalog_track.title, "title_sort": catalog_track.title, "original_title": catalog_track.artist},
        {
            "parent_id": album_id, "guid": guid, "hash": item_hash(guid), "index": index, "absolute_index": disc,
            "year": catalog_track.year, "originally_available_at": year_seconds(catalog_track.year),
            "user_fields": user_fields, "tags_genre": "|".join(genres),
        },
        genres, where=catalog_track.path,
    )


def current_values(item: lc.PlexItem) -> dict[str, object]:
    """Give the planned columns of a row as Plex holds them.

    Args:
        item: The row

    Returns:
        The values by column name
    """
    return {
        "parent_id": item.parent_id or None, "guid": item.guid, "hash": item.hash, "index": item.index,
        "absolute_index": item.disc, "year": item.year, "originally_available_at": item.date_seconds,
        "user_fields": item.user_fields, "tags_genre": item.tags_genre,
    }


def find_changes(plan: RepairPlan, snapshot: lc.Snapshot) -> None:
    """Compare every planned row with the row that Plex holds, and record the columns that change.

    A new row changes in every column. The locks are compared as text, so a row that holds "lockedFields=" (no lock) is rewritten with an empty text.

    Args:
        plan: The plan, with its rows
        snapshot: The rows of the section
    """
    for row_id, row in plan.rows.items():
        if row.new:
            plan.title_changes.add(row_id)
            plan.value_changes[row_id] = list(VALUE_COLUMNS[row.item_type])
            plan.genre_changes.add(row_id)
            continue
        item = snapshot.items[row_id]
        have = {"title": item.title, "title_sort": item.title_sort, "original_title": item.track_artist or None}
        for column, value in row.titles.items():
            if (have[column] or None) != (value or None):
                plan.title_changes.add(row_id)
                if column == "title":
                    plan.name_changes.add(row_id)
        values = current_values(item)
        changed = []
        for column in VALUE_COLUMNS[row.item_type]:
            want = row.values[column]
            if column == "user_fields":
                if str(values[column] or "") != str(want):
                    changed.append(column)
            elif column == "tags_genre":
                if (values[column] or "") != want:
                    changed.append(column)
            elif values[column] != want:
                changed.append(column)
        if changed:
            plan.value_changes[row_id] = changed
        if item.genres != row.genres:
            plan.genre_changes.add(row_id)
    # A row whose title columns or genres change also gets a new time of change.
    for row_id in plan.title_changes | plan.genre_changes:
        plan.value_changes.setdefault(row_id, [])

################################################################################
### The plan database
################################################################################

PLAN_SCHEMA = """
CREATE TABLE new_items (
    id INTEGER PRIMARY KEY, library_section_id INTEGER, metadata_type INTEGER, parent_id INTEGER, guid TEXT,
    hash TEXT, title TEXT, title_sort TEXT, year INTEGER, originally_available_at INTEGER, user_fields TEXT,
    tags_genre TEXT, added_at INTEGER
);
CREATE TABLE set_titles (id INTEGER PRIMARY KEY, title TEXT, title_sort TEXT, original_title TEXT);
CREATE TABLE set_values (
    id INTEGER PRIMARY KEY, parent_id INTEGER, guid TEXT, hash TEXT, "index" INTEGER, absolute_index INTEGER,
    year INTEGER, originally_available_at INTEGER, user_fields TEXT, tags_genre TEXT
);
CREATE TABLE set_genres (item_id INTEGER, position INTEGER, tag TEXT, PRIMARY KEY (item_id, position));
CREATE TABLE genre_items (item_id INTEGER PRIMARY KEY);
CREATE TABLE delete_items (id INTEGER PRIMARY KEY);
CREATE TABLE facts (name TEXT PRIMARY KEY, value);
"""


def write_plan_database(plan: RepairPlan, path: Path, now: int) -> None:
    """Write a plan to a new plan database, which the SQL of apply_statements reads.

    Every planned row is in set_values with all of its planned columns (a value that does not change is written
    again with the same value), so that the SQL stays simple. Only the rows that change are listed.

    Args:
        plan: The plan
        path: The file to write (it is replaced)
        now: The time of the run, in seconds since 1970
    """
    path.unlink(missing_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.executescript(PLAN_SCHEMA)
        with connection:
            for row_id in plan.new_ids:
                row = plan.rows[row_id]
                connection.execute(
                    "INSERT INTO new_items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        row_id, plan.section, row.item_type, row.values.get("parent_id"), row.values["guid"],
                        row.values["hash"], row.titles["title"], row.titles["title_sort"], row.values.get("year"),
                        row.values.get("originally_available_at"), row.values["user_fields"], row.values["tags_genre"],
                        row.added_at if row.added_at is not None else now,
                    ),
                )
            connection.executemany(
                "INSERT INTO set_titles VALUES (?, ?, ?, ?)",
                [
                    (row_id, plan.rows[row_id].titles["title"], plan.rows[row_id].titles["title_sort"],
                     plan.rows[row_id].titles.get("original_title"))
                    for row_id in sorted(plan.title_changes) if not plan.rows[row_id].new
                ],
            )
            rows = []
            for row_id in sorted(plan.value_changes):
                row = plan.rows[row_id]
                if row.new:
                    continue
                values = {column: row.values.get(column) for column in PLAN_COLUMNS}
                # A column that the type does not plan keeps the value of Plex (the SQL writes it only where it is set).
                rows.append((row_id, *[values[column] for column in PLAN_COLUMNS]))
            connection.executemany("INSERT INTO set_values VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            for row_id in sorted(plan.genre_changes):
                connection.execute("INSERT INTO genre_items VALUES (?)", (row_id,))
                connection.executemany(
                    "INSERT INTO set_genres VALUES (?, ?, ?)",
                    [(row_id, position, tag) for position, tag in enumerate(plan.rows[row_id].genres)],
                )
            connection.executemany("INSERT INTO delete_items VALUES (?)", [(row_id,) for row_id in plan.deletes])
            connection.executemany(
                "INSERT INTO facts VALUES (?, ?)",
                [("section", plan.section), ("now", now), ("new_rows", len(plan.new_ids))],
            )
    finally:
        connection.close()

################################################################################
### The SQL that applies a plan
################################################################################

# The columns of a new row that do not come from the plan or from the time of the run. A new row is a copy of an
# existing row of the same type and section (the template), so that every other column holds what Plex writes into
# such a row (an empty text in the text columns, never NULL: the tokenizer of the search index fails on NULL).
NEW_ROW_VALUES = {
    "id": "n.id", "library_section_id": "n.library_section_id", "parent_id": "n.parent_id",
    "metadata_type": "n.metadata_type", "guid": "n.guid", "hash": "n.hash", "media_item_count": "0",
    "title": "n.title", "title_sort": "n.title_sort", "original_title": "''", "year": "n.year",
    "originally_available_at": "n.originally_available_at", "user_fields": "n.user_fields",
    "tags_genre": "n.tags_genre", "added_at": "n.added_at", "created_at": "{now}", "updated_at": "{now}",
    "refreshed_at": "{now}", "changed_at": "{stamp}", "resources_changed_at": "{stamp}", "deleted_at": "NULL",
    "extra_data": "NULL", "slug": "''", "available_at": "NULL", "expires_at": "NULL", "duration": "NULL",
}


def new_row_statement(columns: list[str], now: int, change_stamp: int) -> str:
    """Give the statement that makes the new rows of a plan, each from a template row of its type and section.

    The template is the existing row of the same type with the lowest id that the plan does not delete. The guid
    of a new row holds its own id, so the id is given (the counter of the table follows it).

    Args:
        columns: The columns of metadata_items, in order (read from the database)
        now: The time of the run, in seconds since 1970
        change_stamp: The change number of the new rows

    Returns:
        The INSERT statement
    """
    values = []
    for column in columns:
        expression = NEW_ROW_VALUES.get(column)
        values.append(expression.format(now=now, stamp=change_stamp) if expression else f't."{column}"')
    column_list = ", ".join(f'"{column}"' for column in columns)
    return (
        f"INSERT INTO metadata_items ({column_list}) SELECT {', '.join(values)} FROM plan.new_items n "
        "JOIN metadata_items t ON t.id = (SELECT MIN(x.id) FROM metadata_items x WHERE x.library_section_id = n.library_section_id "
        "AND x.metadata_type = n.metadata_type AND x.id NOT IN (SELECT id FROM plan.delete_items) AND x.id < n.id) "
        "ORDER BY n.id"
    )


def apply_statements(plan_file: str, section: int, now: int, change_stamp: int, columns: list[str]) -> list[str]:
    """Give the SQL statements that apply a plan database to a library database, in one transaction.

    The statements run in the SQLite of Plex, so the triggers write the search index with the tokenizer of Plex, and
    every index is written with the collation of Plex. The plan database is attached as plan.

    The order: the new rows, the title columns, the other columns, the genres (the tags that do not exist yet are
    made), and the deletes of the rows without a child. A column that a type does not plan (NULL in set_values for
    an artist) keeps its value, because the statements use the value of the plan only for the types that plan it.
    The statements end with a check that every new row was made.

    Args:
        plan_file: The path of the plan database, as the SQLite of Plex sees it
        section: The Plex section id
        now: The time of the run, in seconds since 1970
        change_stamp: The change number for the rows that change (above every number of the database)
        columns: The columns of metadata_items, in order

    Returns:
        The statements, without BEGIN and COMMIT
    """
    plan_text = plan_file.replace("'", "''")
    return [
        f"ATTACH DATABASE '{plan_text}' AS plan",
        new_row_statement(columns, now, change_stamp),
        # The title columns, only for the rows where they change (the triggers of the search index fire). Plex holds an
        # empty text, never NULL, in these columns.
        "UPDATE metadata_items SET title = COALESCE(s.title, ''), title_sort = COALESCE(s.title_sort, ''), "
        "original_title = CASE WHEN metadata_items.metadata_type = 10 THEN COALESCE(s.original_title, '') "
        "ELSE COALESCE(metadata_items.original_title, '') END "
        "FROM plan.set_titles s WHERE metadata_items.id = s.id",
        # The other columns.
        "UPDATE metadata_items SET "
        "parent_id = CASE WHEN metadata_items.metadata_type IN (9, 10) THEN s.parent_id ELSE metadata_items.parent_id END, "
        "guid = s.guid, hash = s.hash, "
        "\"index\" = CASE WHEN metadata_items.metadata_type = 10 THEN s.\"index\" ELSE metadata_items.\"index\" END, "
        "absolute_index = CASE WHEN metadata_items.metadata_type = 10 THEN s.absolute_index ELSE metadata_items.absolute_index END, "
        "year = CASE WHEN metadata_items.metadata_type IN (9, 10) THEN s.year ELSE metadata_items.year END, "
        "originally_available_at = CASE WHEN metadata_items.metadata_type IN (9, 10) THEN s.originally_available_at "
        "ELSE metadata_items.originally_available_at END, "
        f"user_fields = s.user_fields, tags_genre = s.tags_genre, updated_at = {now}, changed_at = {change_stamp} "
        "FROM plan.set_values s WHERE metadata_items.id = s.id",
        # Genres: the taggings of genre of the rows whose genres change are made again in the order of the plan.
        "DELETE FROM taggings WHERE metadata_item_id IN (SELECT item_id FROM plan.genre_items) "
        "AND tag_id IN (SELECT id FROM tags WHERE tag_type = 1)",
        f"INSERT INTO tags (tag, tag_type, created_at, updated_at) SELECT DISTINCT g.tag, 1, {now}, {now} "
        "FROM plan.set_genres g WHERE NOT EXISTS (SELECT 1 FROM tags t WHERE t.tag_type = 1 AND t.tag = g.tag COLLATE BINARY)",
        "INSERT INTO taggings (metadata_item_id, tag_id, \"index\", created_at) "
        "SELECT g.item_id, (SELECT MIN(t.id) FROM tags t WHERE t.tag_type = 1 AND t.tag = g.tag COLLATE BINARY), "
        f"g.position, {now} FROM plan.set_genres g ORDER BY g.item_id, g.position",
        # The rows without a child, with their taggings.
        "DELETE FROM taggings WHERE metadata_item_id IN (SELECT id FROM plan.delete_items)",
        f"DELETE FROM metadata_items WHERE library_section_id = {section} AND id IN (SELECT id FROM plan.delete_items)",
        # Stop (the shell stops at the first error, and the transaction is not committed) when a new row is missing.
        "SELECT CASE WHEN (SELECT COUNT(*) FROM metadata_items WHERE id IN (SELECT id FROM plan.new_items)) "
        "= (SELECT COUNT(*) FROM plan.new_items) THEN 'new rows: ok' ELSE abs(-9223372036854775807 - 1) END",
    ]


def clear_statements(section: int, now: int, change_stamp: int) -> list[str]:
    """Give the SQL statements that empty every field without a tag behind it, on the artists, albums, and tracks of a section.

    A text field gets an empty text and a number field NULL, as the API writes them (docs/plex-access.md, section 3,
    item 8). The tags of these fields (mood, style, and the others) lose their taggings. Only rows that hold a value
    are changed.

    Args:
        section: The Plex section id
        now: The time of the run, in seconds since 1970
        change_stamp: The change number of the rows that change

    Returns:
        The statements
    """
    music = f"library_section_id = {section} AND metadata_type IN (8, 9, 10)"
    text_columns = [*[column for column in lc.SCALAR_FIELDS.values() if column not in ("rating", "audience_rating")],
                    *lc.PICTURE_FIELDS.values(), *lc.TAG_TEXT_COLUMNS.values()]
    number_columns = ["rating", "audience_rating"]
    text_set = ", ".join(f"{column} = CASE WHEN {column} IS NULL OR {column} = '' THEN {column} ELSE '' END" for column in text_columns)
    number_set = ", ".join(f"{column} = NULL" for column in number_columns)
    held = " OR ".join(
        [f"({column} IS NOT NULL AND {column} <> '')" for column in text_columns]
        + [f"({column} IS NOT NULL AND {column} <> 0)" for column in number_columns]
    )
    tag_types = ", ".join(str(tag_type) for _, tag_type in lc.TAG_FIELDS.values())
    return [
        f"UPDATE metadata_items SET {text_set}, {number_set}, updated_at = {now}, changed_at = {change_stamp} "
        f"WHERE {music} AND ({held})",
        f"DELETE FROM taggings WHERE tag_id IN (SELECT id FROM tags WHERE tag_type IN ({tag_types})) "
        f"AND metadata_item_id IN (SELECT id FROM metadata_items WHERE {music})",
    ]
