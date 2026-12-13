################################################################################
### rules/duplicate_artists.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The rule that each artist has one row per library. A group is the artist
### rows of one Plex section with the same exact title. The row with the lowest
### id (the oldest) stays, and the other rows are merged into it through the
### Plex API. The albums and tracks of the merged rows move to the survivor.
### Albums with the same title are not merged by Plex. They are reported only.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import argparse
import collections
import logging
import sqlite3

# Local imports
from plex_api import PlexServerError
from plex_changes import Change, RunContext

################################################################################
### Constants
################################################################################

NAME = "duplicate-artists"
HELP = "Each artist has one row per library: merge the rows of an artist into the oldest row."
METHOD = "api"

ARTIST_TYPE = 8
ALBUM_TYPE = 9
TRACK_TYPE = 10

logger = logging.getLogger(__name__)

################################################################################
### Read functions
################################################################################

def find_groups(connection: sqlite3.Connection, section: int) -> list[list[tuple[int, str]]]:
    """Find the groups of artist rows with the same exact title in one section.

    The titles are compared in Python, so that the stand-in collation of the
    read-only connection (which ignores case) does not join different titles.

    Args:
        connection: The read-only connection to the Plex library database
        section: The Plex section id

    Returns:
        The groups with 2 or more rows, sorted by title. Each group is a list of
        (row id, title), sorted by row id.
    """
    rows = connection.execute(
        "SELECT id, title FROM metadata_items WHERE metadata_type = ? AND library_section_id = ?",
        (ARTIST_TYPE, section),
    ).fetchall()
    by_title: dict[str, list[tuple[int, str]]] = collections.defaultdict(list)
    for row_id, title in rows:
        by_title[title].append((row_id, title))
    return [sorted(by_title[title]) for title in sorted(by_title) if len(by_title[title]) > 1]


def count_children(connection: sqlite3.Connection, artist_id: int) -> tuple[int, int]:
    """Count the albums and the tracks of an artist row.

    Args:
        connection: The read-only connection to the Plex library database
        artist_id: The row id of the artist

    Returns:
        The number of albums and the number of tracks
    """
    albums = connection.execute(
        "SELECT COUNT(*) FROM metadata_items WHERE parent_id = ? AND metadata_type = ?",
        (artist_id, ALBUM_TYPE),
    ).fetchone()[0]
    tracks = connection.execute(
        "SELECT COUNT(*) FROM metadata_items track JOIN metadata_items album ON track.parent_id = album.id "
        "WHERE album.parent_id = ? AND track.metadata_type = ?",
        (artist_id, TRACK_TYPE),
    ).fetchone()[0]
    return albums, tracks


def count_shared_album_titles(connection: sqlite3.Connection, artist_ids: list[int]) -> int:
    """Count the album titles that occur under more than one of the artist rows.

    Args:
        connection: The read-only connection to the Plex library database
        artist_ids: The row ids of one group

    Returns:
        The number of titles that occur under 2 or more of the rows
    """
    placeholders = ", ".join("?" for _ in artist_ids)
    rows = connection.execute(
        f"SELECT parent_id, title FROM metadata_items WHERE metadata_type = ? AND parent_id IN ({placeholders})",
        [ALBUM_TYPE] + artist_ids,
    ).fetchall()
    rows_of_title: dict[str, set[int]] = collections.defaultdict(set)
    for parent_id, title in rows:
        rows_of_title[title].add(parent_id)
    return sum(1 for parents in rows_of_title.values() if len(parents) > 1)

################################################################################
### Rule functions
################################################################################

def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the options of the rule. This rule has none.

    Args:
        parser: The parser of plex_tagger.py
    """


def find_changes(context: RunContext) -> list[Change]:
    """Find the groups of duplicate artists. Nothing is changed.

    There is one change for each group. The change keeps the row with the lowest
    id and merges the other rows into it. A second run finds no group.

    Args:
        context: The context of the run

    Returns:
        One change for each group, ordered by library, section, and title
    """
    changes: list[Change] = []
    for library in context.libraries:
        for section in context.sections[library]:
            for group in find_groups(context.library_database, section):
                ids = [row_id for row_id, _ in group]
                title = group[0][1]
                parts = []
                for row_id in ids:
                    albums, tracks = count_children(context.library_database, row_id)
                    parts.append(f"{row_id} ({albums} albums, {tracks} tracks)")
                shared = count_shared_album_titles(context.library_database, ids)
                message = f"{shared} album title(s) occur under more than one row" if shared else ""
                changes.append(
                    Change(
                        rule=NAME, library=library, item_type="artist", item_id=str(ids[0]), count=len(ids),
                        where=title, field="merge", old_value="; ".join(parts), new_value=str(ids[0]),
                        method=METHOD, message=message,
                    )
                )
    logger.info(f"{NAME}: {len(changes)} group(s) of duplicate artists")
    return changes


def find_group_rows(context: RunContext, change: Change) -> tuple[list[int], int]:
    """Read the rows of the group of a change again from the working copy.

    Args:
        context: The context of the run
        change: The change of one group

    Returns:
        The row ids of the group in order, and the Plex section id

    Raises:
        ValueError: If the group in the database is no longer the group of the change
    """
    survivor = int(change.item_id)
    row = context.library_database.execute(
        "SELECT library_section_id, title FROM metadata_items WHERE id = ? AND metadata_type = ?",
        (survivor, ARTIST_TYPE),
    ).fetchone()
    if row is None:
        raise ValueError(f"Artist row {survivor} is not in the database")
    section, title = row
    # The survivor must still be the lowest id of its group.
    group = next((g for g in find_groups(context.library_database, section) if g[0][0] == survivor), [])
    ids = [row_id for row_id, _ in group]
    if len(ids) != change.count or title != change.where:
        raise ValueError(f"The rows of {change.where!r} in the database are not the rows of the change")
    return ids, section


def apply_change(change: Change, context: RunContext) -> None:
    """Merge the rows of one group on the scratch server, and check the result.

    Before the merge every row must be an artist row of the expected section
    with the expected title on the server. After the merge the survivor must
    exist and the other rows must be gone.

    Args:
        change: The change of one group
        context: The context of the run

    Raises:
        PlexServerError: If a row is not as expected before or after the merge, or the call fails
        ValueError: If the working copy no longer holds the group of the change
    """
    ids, section = find_group_rows(context, change)
    client = context.client
    for row_id in ids:
        item = client.get_item(row_id)
        if item is None:
            raise PlexServerError(f"Artist row {row_id} of {change.where!r} is not on the scratch server")
        if item.get("type") != "artist" or item.get("title") != change.where or item.get("librarySectionID") != section:
            raise PlexServerError(
                f"Row {row_id} on the scratch server is not the artist {change.where!r} of section {section}"
            )
    client.merge_items(ids[0], ids[1:])
    if client.get_item(ids[0]) is None:
        raise PlexServerError(f"After the merge the artist row {ids[0]} of {change.where!r} is gone")
    for row_id in ids[1:]:
        if client.get_item(row_id) is not None:
            raise PlexServerError(f"After the merge the artist row {row_id} of {change.where!r} is still there")
