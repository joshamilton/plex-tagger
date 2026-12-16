#!/usr/bin/env python
################################################################################
### library_compare.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The comparison of a Plex music library with its catalog, for the rule
### rebuild-library. It holds three things. The values that Plex must hold, built
### from the catalog (the standards of music-tagger). The state that Plex holds,
### read from a copy of the database (the dry run) or from the API of the
### test server (the run). And the differences, which are either reported as
### findings or turned into the calls of the fill step.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import collections
import datetime
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Callable, Optional

# Local imports
from plex_api import ALBUM_TYPE, ARTIST_TYPE, BATCH_SIZE, TRACK_TYPE, PlexClient
from plex_data import DISC_FOLDER, CatalogTrack, relative_path

################################################################################
### Constants
################################################################################

TYPE_NAMES = {ARTIST_TYPE: "artist", ALBUM_TYPE: "album", TRACK_TYPE: "track"}

# The fields that a scan reads and the module locks, by item type (names of the lock list of Plex).
READ_FIELDS = {
    ARTIST_TYPE: ["title"],
    ALBUM_TYPE: ["title"],
    TRACK_TYPE: ["title", "index", "absoluteIndex"],
}

# The fields that must be empty on artists, albums, and tracks, by the names of the API (tested,
# docs/plex-access.md, section 3). A value is cleared with an empty value and a lock. A text or number field is
# a column of metadata_items.
SCALAR_FIELDS = {
    "summary": "summary", "studio": "studio", "tagline": "tagline", "contentRating": "content_rating",
    "audienceRating": "audience_rating", "rating": "rating",
}
# A picture is a column of metadata_items. The answer of the API shows it as a key (thumb, art, banner, theme)
# or as an entry of the list Image (clearLogo as clearLogo, squareArt as backgroundSquare).
PICTURE_FIELDS = {
    "thumb": "user_thumb_url", "art": "user_art_url", "banner": "user_banner_url", "theme": "user_music_url",
    "clearLogo": "user_clear_logo_url", "squareArt": "user_square_art_url",
}
IMAGE_TYPES = {"clearLogo": "clearLogo", "squareArt": "backgroundSquare"}
# A tag is a row of taggings joined to tags (the tag type), and the key of the list in the answer of the API.
TAG_FIELDS = {
    "mood": ("Mood", 300), "style": ("Style", 301), "label": ("Label", 11), "format": ("Format", 302),
    "subformat": ("Subformat", 303), "collection": ("Collection", 2), "country": ("Country", 8),
    "similar": ("Similar", 305),
}
# The text copies of two tag fields, a column of metadata_items (names separated by |).
TAG_TEXT_COLUMNS = {"collection": "tags_collection", "country": "tags_country"}
GENRE_TAG_TYPE = 1
# Every field that must be empty is locked, also when it is empty (tested, docs/plex-access.md, section 3). The
# names are the names of the lock list of Plex.
EMPTY_FIELDS = [*SCALAR_FIELDS, *TAG_FIELDS, *PICTURE_FIELDS]
# The names of the rows of the report: the name of the field in snake case, and one name for all pictures.
CLEAR_NAMES = {
    **{name: re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower() for name in SCALAR_FIELDS},
    **{name: "picture" for name in PICTURE_FIELDS},
    **{name: name for name in TAG_FIELDS},
}

# What the utility needs from the catalog: the album folder (a folder named [YYYY] Album) and the file
# name NN - Title in the path, a four-digit DATE, and an ARTIST tag. A track that lacks one is skipped.
ALBUM_FOLDER_NAME = re.compile(r"^\[\d{4}\] .+")
FILE_NAME = re.compile(r"^\d+ - .+")
FOLDER_COUNTS = (4, 5)

# The number of parts of compare_library, which a progress bar counts.
COMPARE_CHECKS = 5


logger = logging.getLogger(__name__)

################################################################################
### Findings
################################################################################

@dataclass
class Finding:
    """All differences of one kind, with every one as an example.

    Attributes:
        kind: The name of the check, for example "track_title"
        item_type: "artist", "album", "track", or "catalog"
        count: The number of differences
        examples: Every difference, as (where, old value, new value)
    """

    kind: str
    item_type: str
    count: int = 0
    examples: list[tuple[str, str, str]] = field(default_factory=list)


class Findings:
    """The findings of one library, by kind, in the order that the kinds were first found."""

    def __init__(self) -> None:
        """Start with no finding."""
        self.by_kind: dict[str, Finding] = {}

    def add(self, kind: str, item_type: str, where: str, old: object, new: object) -> None:
        """Record one difference.

        Args:
            kind: The name of the check
            item_type: "artist", "album", "track", or "catalog"
            where: A readable place: the path or the name of the item
            old: The value in Plex (or the wrong value)
            new: The value that the catalog calls for
        """
        finding = self.by_kind.setdefault(kind, Finding(kind, item_type))
        finding.count += 1
        finding.examples.append((where, str(old), str(new)))

    def total(self) -> int:
        """The number of differences of all kinds."""
        return sum(finding.count for finding in self.by_kind.values())

################################################################################
### What Plex must hold (built from the catalog)
################################################################################

@dataclass
class ExpectedAlbum:
    """The album that one album folder makes.

    Attributes:
        artist_row: The name of the artist row
        title: The ALBUM tag (of the first track, when the tracks disagree)
        folder: The album folder below the library folder
        date: The earliest DATE of the tracks as YYYY-01-01, or an empty text when no DATE is valid
        genres: The distinct GENRE tags of the tracks, in order of first use
        tracks: The catalog tracks of the folder, sorted by path
    """

    artist_row: str
    title: str
    folder: str
    date: str
    genres: list[str]
    tracks: list[CatalogTrack]


@dataclass
class Expected:
    """The values that the catalog calls for, for one library.

    Attributes:
        library: "lossless" or "lossy"
        tracks: The catalog tracks by path
        albums: The albums by (artist row, album folder)
        artists: The genres of each artist row, by name
        skipped: The reason for each skipped track, by path
    """

    library: str
    tracks: dict[str, CatalogTrack]
    albums: dict[tuple[str, str], ExpectedAlbum]
    artists: dict[str, list[str]]
    skipped: dict[str, str] = field(default_factory=dict)

    def album_of(self, track: CatalogTrack) -> ExpectedAlbum:
        """Find the album of a catalog track."""
        return self.albums[(track.artist_row, track.album_folder)]


def year_date(year: Optional[int]) -> str:
    """Write a year as the date that Plex holds: January 1.

    Args:
        year: The year, or None

    Returns:
        YYYY-01-01, or an empty text for None
    """
    return f"{year:04d}-01-01" if year is not None else ""


def track_genres(track: CatalogTrack) -> list[str]:
    """Give the genres that a track must hold: its GENRE tag, or none.

    Args:
        track: A catalog track

    Returns:
        A list of zero or one genre. A GENRE tag is one genre of the allowed list, so it is not split.
    """
    return [track.genre] if track.genre else []


def find_skip_reason(track: CatalogTrack) -> str:
    """Say why the utility cannot use a catalog track, or give an empty text when it can.

    The utility needs a four-digit DATE (it sets January 1 of that year), the path
    Super-Genre/Genre/Artist/[Grouping]/[YYYY] Album[/Disc N]/NN - Title (it finds the
    album folder from the path), and an ARTIST tag (it becomes the track artist).

    Args:
        track: A catalog track

    Returns:
        The reason, or an empty text
    """
    if track.year is None:
        return "DATE is not a four-digit year"
    if not track.artist:
        return "no ARTIST tag"
    parts = track.path.split("/")
    folders = parts[:-1]
    if folders and DISC_FOLDER.match(folders[-1]):
        folders = folders[:-1]
    if len(folders) not in FOLDER_COUNTS or not ALBUM_FOLDER_NAME.match(folders[-1]) or not FILE_NAME.match(parts[-1]):
        return "the path is not Super-Genre/Genre/Artist/[Grouping]/[YYYY] Album[/Disc N]/NN - Title"
    return ""


def build_expected(library: str, all_tracks: list[CatalogTrack]) -> Expected:
    """Build the values that Plex must hold from the catalog tracks of a library.

    A track that the utility cannot use (find_skip_reason) is left out of the values, and its
    path and reason are kept in skipped.

    Args:
        library: "lossless" or "lossy"
        all_tracks: The catalog tracks, sorted by path

    Returns:
        The expected albums and artists
    """
    albums: dict[tuple[str, str], ExpectedAlbum] = {}
    artists: dict[str, list[str]] = collections.defaultdict(list)
    skipped = {track.path: reason for track in all_tracks if (reason := find_skip_reason(track))}
    tracks = [track for track in all_tracks if track.path not in skipped]
    for track in tracks:
        key = (track.artist_row, track.album_folder)
        album = albums.get(key)
        if album is None:
            album = albums[key] = ExpectedAlbum(track.artist_row, track.album, track.album_folder, "", [], [])
        album.tracks.append(track)
        if track.genre and track.genre not in album.genres:
            album.genres.append(track.genre)
        if track.genre and track.genre not in artists[track.artist_row]:
            artists[track.artist_row].append(track.genre)
        artists.setdefault(track.artist_row, [])
    for album in albums.values():
        years = [track.year for track in album.tracks if track.year is not None]
        album.date = year_date(min(years)) if years else ""
    return Expected(library, {track.path: track for track in tracks}, albums, dict(artists), skipped)

################################################################################
### What Plex holds
################################################################################

@dataclass
class PlexItem:
    """One artist, album, or track as Plex holds it.

    Attributes:
        row_id: The Plex row id
        item_type: 8, 9, or 10
        parent_id: The row id of the parent (0 for an artist)
        title: The title
        title_sort: The sort title (equal to the title when Plex shows none)
        index: The track number (a track only)
        disc: The disc number (a track only)
        year: The year, or None
        date: The date as YYYY-MM-DD, or an empty text
        track_artist: The track artist (a track only)
        genres: The genres, in order (an artist or an album)
        path: The path of the file below the library folder (a track only)
        extras: The fields that must be empty and are not, as {name of the field: the values, or the names of the tags}
        locked: The names of the locked fields, or None when the source shows none
    """

    row_id: int
    item_type: int
    parent_id: int
    title: str
    title_sort: str
    index: Optional[int] = None
    disc: Optional[int] = None
    year: Optional[int] = None
    date: str = ""
    track_artist: str = ""
    genres: list[str] = field(default_factory=list)
    path: str = ""
    extras: dict[str, list[str]] = field(default_factory=dict)
    locked: Optional[set[str]] = None


@dataclass
class Snapshot:
    """The artists, albums, and tracks of one library section, by row id."""

    section: int
    items: dict[int, PlexItem] = field(default_factory=dict)

    def of_type(self, item_type: int) -> list[PlexItem]:
        """The items of one type, sorted by row id."""
        return sorted((item for item in self.items.values() if item.item_type == item_type), key=lambda i: i.row_id)


def date_text(seconds: Optional[int]) -> str:
    """Write a Plex time (seconds since 1970, UTC) as YYYY-MM-DD.

    Args:
        seconds: The value of the column, or None

    Returns:
        The date, or an empty text for None
    """
    if seconds is None:
        return ""
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%d")


def read_snapshot_from_database(connection: sqlite3.Connection, section: int, library: str) -> Snapshot:
    """Read a library section from a copy of the Plex library database (the dry run).

    Locks are not read, because the numbers of the lock list are not known.

    Args:
        connection: A read-only connection to the copy
        section: The Plex section id
        library: "lossless" or "lossy"

    Returns:
        The snapshot
    """
    snapshot = Snapshot(section)
    tag_type_names = {tag_type: name for name, (_, tag_type) in TAG_FIELDS.items()}
    genres: dict[int, list[str]] = collections.defaultdict(list)
    tags: dict[int, dict[str, list[str]]] = collections.defaultdict(lambda: collections.defaultdict(list))
    for item_id, tag, tag_type in connection.execute(
        "SELECT tg.metadata_item_id, t.tag, t.tag_type FROM taggings tg JOIN tags t ON t.id = tg.tag_id "
        "JOIN metadata_items m ON m.id = tg.metadata_item_id "
        f"WHERE t.tag_type IN ({', '.join(str(number) for number in [GENRE_TAG_TYPE, *tag_type_names])}) "
        "AND m.library_section_id = ? ORDER BY tg.metadata_item_id, tg.\"index\"",
        (section,),
    ):
        if tag_type == GENRE_TAG_TYPE:
            genres[item_id].append(tag)
        else:
            tags[item_id][tag_type_names[tag_type]].append(tag)
    columns = [*SCALAR_FIELDS.values(), *PICTURE_FIELDS.values(), *TAG_TEXT_COLUMNS.values()]
    query = (
        "SELECT id, metadata_type, parent_id, title, title_sort, \"index\", absolute_index, year, "
        "originally_available_at, original_title, " + ", ".join(columns) + " "
        "FROM metadata_items WHERE library_section_id = ? AND metadata_type IN (8, 9, 10)"
    )
    for row in connection.execute(query, (section,)):
        row_id, item_type, parent_id, title, title_sort, index, disc, year, date, original = row[:10]
        item = PlexItem(
            row_id, item_type, parent_id or 0, title or "", title_sort or "", index, disc or None, year,
            date_text(date), original or "", genres.get(row_id, []),
        )
        values = dict(zip(columns, row[10:]))
        for name, column in {**SCALAR_FIELDS, **PICTURE_FIELDS}.items():
            if values[column] not in (None, "", 0):
                item.extras[name] = [str(values[column])]
        for name, names in tags.get(row_id, {}).items():
            item.extras[name] = list(names)
        for name, column in TAG_TEXT_COLUMNS.items():
            if name not in item.extras and values[column]:
                item.extras[name] = [text for text in str(values[column]).split("|") if text]
        snapshot.items[row_id] = item
    files = connection.execute(
        "SELECT t.id, MIN(mp.file) FROM metadata_items t "
        "JOIN media_items mi ON mi.metadata_item_id = t.id JOIN media_parts mp ON mp.media_item_id = mi.id "
        "WHERE t.metadata_type = 10 AND t.library_section_id = ? GROUP BY t.id",
        (section,),
    )
    for track_id, file in files:
        try:
            snapshot.items[track_id].path = relative_path(file, library)
        except ValueError:
            snapshot.items[track_id].path = ""
    return snapshot


def read_item_from_answer(item: dict, item_type: int, library: str) -> PlexItem:
    """Make one item from the answer of the Plex API (a list or a read by id).

    A sort title that the answer does not show is equal to the title (tested).

    Args:
        item: The item as a dict
        item_type: 8, 9, or 10
        library: "lossless" or "lossy"

    Returns:
        The item
    """
    title = item.get("title", "")
    plex_item = PlexItem(
        int(item["ratingKey"]), item_type, int(item.get("parentRatingKey", 0) or 0), title,
        item.get("titleSort", title), item.get("index"), item.get("parentIndex"), item.get("year"),
        item.get("originallyAvailableAt", ""), item.get("originalTitle", ""),
        [genre["tag"] for genre in item.get("Genre", [])],
    )
    if item_type == TRACK_TYPE:
        try:
            plex_item.path = relative_path(item["Media"][0]["Part"][0]["file"], library)
        except (KeyError, IndexError, ValueError):
            plex_item.path = ""
    for name in SCALAR_FIELDS:
        if item.get(name) not in (None, "", 0):
            plex_item.extras[name] = [str(item[name])]
    for name, (key, _) in TAG_FIELDS.items():
        if item.get(key):
            plex_item.extras[name] = [entry.get("tag", "") for entry in item[key]]
    # A banner is shown as a key with an empty text, and only while a banner is set (tested).
    for name in PICTURE_FIELDS:
        if name == "banner" and "banner" in item:
            plex_item.extras[name] = [str(item["banner"] or "set")]
        elif item.get(name):
            plex_item.extras[name] = [str(item[name])]
    image_urls = {entry.get("type"): entry.get("url", "") for entry in item.get("Image", [])}
    for name, image_type in IMAGE_TYPES.items():
        if image_type in image_urls:
            plex_item.extras[name] = [image_urls[image_type] or "set"]
    if "Field" in item:
        plex_item.locked = {entry["name"] for entry in item["Field"] if entry.get("locked")}
    return plex_item


def read_snapshot_from_server(
    client: PlexClient, section: int, library: str, progress: Optional[Callable[[int], None]] = None
) -> Snapshot:
    """Read a library section through the API of the test server, with the genres and the locks.

    The lists give the row ids. The read of each item by id gives the values, all genres (a list shows two)
    and the lock list. The library is read one page at a time (PlexClient.iter_item_answers), and each answer
    becomes a PlexItem at once, so that the answers of the API (about 13 KiB for each track) are not kept.

    Args:
        client: The client of the test server
        section: The Plex section id
        library: "lossless" or "lossy"
        progress: A function that is called with the number of items of each batch that is read by id
            (the lists are short and are not counted). Default: none.

    Returns:
        The snapshot
    """
    snapshot = Snapshot(section)
    for item_type in (ARTIST_TYPE, ALBUM_TYPE, TRACK_TYPE):
        for item in client.iter_item_answers(section, item_type, progress=progress):
            plex_item = read_item_from_answer(item, item_type, library)
            if plex_item.locked is None:
                plex_item.locked = set()
            snapshot.items[plex_item.row_id] = plex_item
    return snapshot

################################################################################
### Predict the scan
################################################################################

def predict_rows(expected: Expected) -> list[tuple[str, str, list[str]]]:
    """Predict the album rows that a scan can mix, by the position rule (tested, docs/plex-schema.md, section 4.2).

    A scanned track joins the first row of the same artist and the same title in which its
    position (disc number or -1, track number) is free. It starts a new row when every row
    holds that position. Which row a folder reaches depends on the order of the scan, and the
    order is not known. This function takes the order that mixes the most: the folder with the
    fewest positions first (then the folder whose path sorts first). On six test libraries of
    real files the rows that the scan mixed were always in this prediction, and it names
    more groups than the scan mixed.

    Args:
        expected: The expected values of the library

    Returns:
        The rows with more than one folder, each as (artist row, album title, sorted album folders)
    """
    rows_of_group: dict[tuple[str, str], list[dict]] = collections.defaultdict(list)

    def position_count(key: tuple[str, str]) -> int:
        return len({(track.disc_position or -1, track.track_position) for track in expected.albums[key].tracks})

    for key in sorted(expected.albums, key=lambda key: (position_count(key), key[1])):
        album = expected.albums[key]
        for track in album.tracks:
            position = (track.disc_position or -1, track.track_position)
            for row in rows_of_group[(album.artist_row, track.album)]:
                if position not in row["positions"]:
                    break
            else:
                row = {"positions": set(), "folders": set()}
                rows_of_group[(album.artist_row, track.album)].append(row)
            row["positions"].add(position)
            row["folders"].add(album.folder)
    return [
        (group[0], group[1], sorted(row["folders"]))
        for group, rows in sorted(rows_of_group.items()) for row in rows if len(row["folders"]) > 1
    ]

################################################################################
### Compare Plex with the catalog
################################################################################

@dataclass
class Matched:
    """The tracks, albums, and artists of a snapshot linked to the catalog.

    Attributes:
        tracks: The pairs of a Plex track and its catalog track
        album_expected: The expected album of each Plex album row (None when the row holds more than one folder or none)
        folders_of_row: The album folders of the tracks of each Plex album row
        skipped_ids: The Plex rows that nothing is compared or changed for: the tracks that are skipped, and the
            albums and artists that hold skipped tracks only
    """

    tracks: list[tuple[PlexItem, CatalogTrack]]
    album_expected: dict[int, Optional[ExpectedAlbum]]
    folders_of_row: dict[int, set[str]]
    skipped_ids: set[int] = field(default_factory=set)


def match_tracks(snapshot: Snapshot, expected: Expected, findings: Optional[Findings] = None) -> Matched:
    """Link each Plex track to its catalog track by the path of the file (NFC, below the library folder).

    A track without a partner and a catalog track without a partner are recorded as findings. A skipped
    track has a partner and is left out of the links.

    Args:
        snapshot: The Plex state
        expected: The expected values
        findings: Where the unmatched tracks are recorded, or None

    Returns:
        The links
    """
    pairs: list[tuple[PlexItem, CatalogTrack]] = []
    seen: set[str] = set()
    folders_of_row: dict[int, set[str]] = collections.defaultdict(set)
    albums_of_row: dict[int, set[tuple[str, str]]] = collections.defaultdict(set)
    skipped_ids: set[int] = set()
    skipped_parents: set[int] = set()
    for track in snapshot.of_type(TRACK_TYPE):
        if track.path in expected.skipped:
            seen.add(track.path)
            skipped_ids.add(track.row_id)
            skipped_parents.add(track.parent_id)
            continue
        catalog = expected.tracks.get(track.path)
        if catalog is None:
            if findings is not None:
                findings.add("missing_track", "track", track.path or track.title, "in Plex", "not in the catalog")
            continue
        pairs.append((track, catalog))
        seen.add(track.path)
        folders_of_row[track.parent_id].add(catalog.album_folder)
        albums_of_row[track.parent_id].add((catalog.artist_row, catalog.album_folder))
    if findings is not None:
        for path in expected.tracks:
            if path not in seen:
                findings.add("missing_track", "track", path, "not in Plex", "in the catalog")
    album_expected = {
        row_id: expected.albums[next(iter(keys))] if len(keys) == 1 else None
        for row_id, keys in albums_of_row.items()
    }
    # An album that holds skipped tracks only is left alone, and so is an artist that holds such albums only.
    skipped_albums = skipped_parents - set(albums_of_row)
    albums = snapshot.of_type(ALBUM_TYPE)
    artists_with_albums = {album.parent_id for album in albums if album.row_id not in skipped_albums}
    skipped_artists = {album.parent_id for album in albums if album.row_id in skipped_albums} - artists_with_albums
    skipped_ids |= skipped_albums | skipped_artists
    return Matched(pairs, album_expected, dict(folders_of_row), skipped_ids)


def compare_library(
    snapshot: Snapshot, expected: Expected, findings: Findings, progress: Optional[Callable[[int], None]] = None
) -> Matched:
    """Compare the Plex state with the catalog under every standard of the rule.

    The comparison has COMPARE_CHECKS parts: the match of the tracks, the tracks, the albums, the artists, and
    the sort titles and the values that must be empty.

    Args:
        snapshot: The Plex state
        expected: The expected values
        findings: Where the differences are recorded
        progress: A function that is called with 1 after each part (default: none)

    Returns:
        The links between Plex rows and the catalog
    """
    def tick() -> None:
        if progress is not None:
            progress(1)

    matched = match_tracks(snapshot, expected, findings)
    tick()
    for track, catalog in matched.tracks:
        where = catalog.path
        if track.title != catalog.title:
            findings.add("track_title", "track", where, track.title, catalog.title)
        if track.index != catalog.track_position:
            findings.add("track_number", "track", where, track.index, catalog.track_number)
        if (track.disc or None) != catalog.disc_position:
            findings.add("disc_number", "track", where, track.disc, catalog.disc_number)
        want_date = year_date(catalog.year)
        if want_date and (track.date != want_date or track.year != catalog.year):
            findings.add("track_date", "track", where, f"{track.year} {track.date}", want_date)
        if track.track_artist != catalog.artist:
            findings.add("track_artist", "track", where, track.track_artist, catalog.artist)
        if track.genres != track_genres(catalog):
            findings.add("track_genres", "track", where, "; ".join(track.genres), "; ".join(track_genres(catalog)))
    tick()
    albums = snapshot.of_type(ALBUM_TYPE)
    artists_by_id = {artist.row_id: artist for artist in snapshot.of_type(ARTIST_TYPE)}
    rows_of_folder: dict[tuple[str, str], list[int]] = collections.defaultdict(list)
    for album in albums:
        if album.row_id in matched.skipped_ids:
            continue
        want = matched.album_expected.get(album.row_id)
        artist = artists_by_id.get(album.parent_id)
        where = f"{artist.title if artist else '?'} / {album.title}"
        folders = matched.folders_of_row.get(album.row_id, set())
        if len(folders) > 1:
            findings.add("album_rows", "album", where, f"row {album.row_id}: {len(folders)} folders", "one folder")
        if len(folders) == 1 and want is not None:
            rows_of_folder[(want.artist_row, want.folder)].append(album.row_id)
        if not folders:
            findings.add("album_rows", "album", where, f"row {album.row_id}: no track", "at least one track")
        if want is None:
            continue
        if album.title != want.title:
            findings.add("album_title", "album", where, album.title, want.title)
        if artist is not None and artist.title != want.artist_row:
            findings.add("artist_row", "album", where, artist.title, want.artist_row)
        if want.date and (album.date != want.date or album.year != int(want.date[:4])):
            findings.add("album_date", "album", where, f"{album.year} {album.date}", want.date)
        if album.genres != want.genres:
            findings.add("album_genres", "album", where, "; ".join(album.genres), "; ".join(want.genres))
    for key, row_ids in rows_of_folder.items():
        if len(row_ids) > 1:
            findings.add("album_rows", "album", f"{key[0]} / {key[1]}", f"rows {row_ids}", "one row")
    tick()
    for artist in snapshot.of_type(ARTIST_TYPE):
        if artist.row_id in matched.skipped_ids:
            continue
        want_genres = expected.artists.get(artist.title)
        if want_genres is None:
            findings.add("artist_row", "artist", artist.title, artist.title, "no artist of this name in the catalog")
        elif artist.genres != want_genres:
            findings.add("artist_genres", "artist", artist.title, "; ".join(artist.genres), "; ".join(want_genres))
    tick()
    for item in snapshot.items.values():
        if item.row_id in matched.skipped_ids:
            continue
        if item.title_sort != item.title:
            findings.add("sort_title", TYPE_NAMES[item.item_type], item.title, item.title_sort, item.title)
        if item.extras:
            findings.add(
                "empty_field", TYPE_NAMES[item.item_type], item.title,
                ", ".join(f"{name}={', '.join(values)}" for name, values in item.extras.items()), "empty",
            )
    tick()
    return matched

################################################################################
### The rename step: what to send
################################################################################

@dataclass
class RenamePlan:
    """The renames of artist rows and album rows, found by comparing the state with the catalog.

    Attributes:
        artists: The artist rows to rename: row id -> the name from the catalog
        albums: The album rows to rename: row id -> the title from the catalog
        conflicts: The artist rows whose albums want different names (no call is sent for them)
    """

    artists: dict[int, str] = field(default_factory=dict)
    albums: dict[int, str] = field(default_factory=dict)
    conflicts: list[int] = field(default_factory=list)

    def call_count(self) -> int:
        """The number of rename calls: one for each row."""
        return len(self.artists) + len(self.albums)


def plan_renames(snapshot: Snapshot, matched: Matched) -> RenamePlan:
    """Compare the titles of albums and the names of artists with the catalog and list the rows to rename.

    An album row is renamed to the ALBUM tag of its tracks. An artist row is renamed to the name that its albums
    call for (ALBUMARTIST, else ARTIST). A row that holds more than one folder, and a row that is skipped, are left
    alone. An artist row whose albums call for two names is a conflict: no call is sent for it, and the check
    artist_row reports it. A second plan on the renamed state is empty.

    Args:
        snapshot: The Plex state
        matched: The links between Plex rows and the catalog

    Returns:
        The rows to rename
    """
    plan = RenamePlan()
    wanted: dict[int, set[str]] = collections.defaultdict(set)  # artist row id -> the names that its albums call for
    for album in snapshot.of_type(ALBUM_TYPE):
        want = matched.album_expected.get(album.row_id)
        if want is None or album.row_id in matched.skipped_ids:
            continue
        if album.title != want.title:
            plan.albums[album.row_id] = want.title
        wanted[album.parent_id].add(want.artist_row)
    for artist_id, names in wanted.items():
        artist = snapshot.items.get(artist_id)
        if artist is None:
            continue
        if len(names) > 1:
            plan.conflicts.append(artist_id)
        elif artist.title not in names:
            plan.artists[artist_id] = next(iter(names))
    return plan

################################################################################
### The fill step: what to send
################################################################################

@dataclass
class FillPlan:
    """The calls of the fill step, found by comparing the state with the catalog.

    Attributes:
        dates: The tracks and albums to set, by (item type, date): the row ids
        genres: The albums and artists to set, by (item type, tuple of genres): the row ids
        genres_removed: The genres to remove, as (item type, genre, row ids)
        discs: The tracks to set, by disc number (None clears the disc): the row ids
        track_numbers: The tracks to set, by track number: the row ids
        track_titles: The tracks to set, by title: the row ids
        track_artists: The tracks to set, by track artist: the row ids
        sort_titles: The rows that need a sort title, as (item type, row id, text)
        locks: The rows that need only locks on the fields that a scan reads, by item type: the row ids
        unlocks: With locks off, the rows that hold locked fields, by (item type, sorted names of the locked fields): the row ids
        clear_values: The items whose text, number, or picture field must be made empty, by (item type, field): the row ids
        clear_tags: The items that hold a tag that must go, by (item type, field, name of the tag): the row ids
    """

    dates: dict[tuple[int, str], list[int]] = field(default_factory=lambda: collections.defaultdict(list))
    genres: dict[tuple[int, tuple[str, ...]], list[int]] = field(default_factory=lambda: collections.defaultdict(list))
    genres_removed: list[tuple[int, str, list[int]]] = field(default_factory=list)
    discs: dict[Optional[int], list[int]] = field(default_factory=lambda: collections.defaultdict(list))
    track_numbers: dict[int, list[int]] = field(default_factory=lambda: collections.defaultdict(list))
    track_titles: dict[str, list[int]] = field(default_factory=lambda: collections.defaultdict(list))
    track_artists: dict[str, list[int]] = field(default_factory=lambda: collections.defaultdict(list))
    sort_titles: list[tuple[int, int, str]] = field(default_factory=list)
    locks: dict[int, list[int]] = field(default_factory=lambda: collections.defaultdict(list))
    unlocks: dict[tuple[int, tuple[str, ...]], list[int]] = field(default_factory=lambda: collections.defaultdict(list))
    clear_values: dict[tuple[int, str], list[int]] = field(default_factory=lambda: collections.defaultdict(list))
    clear_tags: dict[tuple[int, str, str], list[int]] = field(default_factory=lambda: collections.defaultdict(list))

    def call_count(self) -> int:
        """The number of calls that the plan needs."""
        def batches(ids: list[int]) -> int:
            return -(-len(ids) // BATCH_SIZE)

        total = sum(batches(ids) for ids in self.dates.values()) + sum(batches(ids) for ids in self.genres.values())
        total += sum(batches(ids) for _, _, ids in self.genres_removed)
        total += sum(batches(ids) for ids in self.discs.values())
        total += sum(batches(ids) for ids in self.track_numbers.values())
        total += sum(batches(ids) for ids in self.track_titles.values())
        total += sum(batches(ids) for ids in self.track_artists.values())
        total += len(self.sort_titles) + sum(batches(ids) for ids in self.locks.values())
        total += sum(batches(ids) for ids in self.unlocks.values())
        total += sum(batches(ids) for ids in self.clear_values.values())
        total += sum(batches(ids) for ids in self.clear_tags.values())
        return total


def is_locked(item: PlexItem, names: list[str]) -> bool:
    """Say whether all the named fields of an item are locked."""
    return item.locked is not None and all(name in item.locked for name in names)


def plan_fill(snapshot: Snapshot, expected: Expected, matched: Matched, lock_fields: bool = True) -> FillPlan:
    """Compare the state with the catalog and list only the calls that change something.

    With locks on, a value that is right and locked needs no call, and a value that is right and not
    locked needs a lock. With locks off, a value that is right needs no call, whatever its lock, and every
    item that holds a locked field gets one unlock call for its fields. A second run on a server that is
    filled gives an empty plan.

    Args:
        snapshot: The Plex state with the lock lists
        expected: The expected values
        matched: The links between Plex rows and the catalog
        lock_fields: True to lock the fields that the utility sets, False to unlock every locked field

    Returns:
        The calls to send
    """
    plan = FillPlan()

    def needs_lock(item: PlexItem, names: list[str]) -> bool:
        return lock_fields and not is_locked(item, names)

    # The title that each matched track holds after the calls: a sort title is compared with it, not with the old title.
    wanted_titles: dict[int, str] = {}
    for track, catalog in matched.tracks:
        wanted_titles[track.row_id] = catalog.title
        if (track.disc or None) != catalog.disc_position:
            plan.discs[catalog.disc_position].append(track.row_id)
        # A catalog track with no track number gets no call: the check reports it.
        if catalog.track_position is not None and track.index != catalog.track_position:
            plan.track_numbers[catalog.track_position].append(track.row_id)
        if track.title != catalog.title:
            plan.track_titles[catalog.title].append(track.row_id)
        want_date = year_date(catalog.year)
        if want_date and (track.date != want_date or track.year != catalog.year or needs_lock(track, ["originallyAvailableAt"])):
            plan.dates[(TRACK_TYPE, want_date)].append(track.row_id)
        if track.track_artist != catalog.artist or needs_lock(track, ["originalTitle"]):
            plan.track_artists[catalog.artist].append(track.row_id)
        plan_genres(plan, track, track_genres(catalog), lock_fields)
    for album in snapshot.of_type(ALBUM_TYPE):
        want = matched.album_expected.get(album.row_id)
        if want is None or album.row_id in matched.skipped_ids:
            continue
        if want.date and (album.date != want.date or album.year != int(want.date[:4]) or needs_lock(album, ["originallyAvailableAt", "year"])):
            plan.dates[(ALBUM_TYPE, want.date)].append(album.row_id)
        plan_genres(plan, album, want.genres, lock_fields)
    for artist in snapshot.of_type(ARTIST_TYPE):
        want_genres = expected.artists.get(artist.title)
        if want_genres is not None and artist.row_id not in matched.skipped_ids:
            plan_genres(plan, artist, want_genres, lock_fields)
    for item in snapshot.items.values():
        if item.row_id in matched.skipped_ids:
            continue
        item_needs_lock = needs_lock(item, READ_FIELDS[item.item_type] + EMPTY_FIELDS)
        title = wanted_titles.get(item.row_id, item.title)
        if item.title_sort != title:
            plan.sort_titles.append((item.item_type, item.row_id, title))
        elif needs_lock(item, ["titleSort"]):
            item_needs_lock = True
        if item_needs_lock:
            plan.locks[item.item_type].append(item.row_id)
        if not lock_fields and item.locked:
            plan.unlocks[(item.item_type, tuple(sorted(item.locked)))].append(item.row_id)
        plan_clears(plan, item)
    return plan


def plan_clears(plan: FillPlan, item: PlexItem) -> None:
    """Add the calls that make the fields of an item empty. A field that is empty needs no call.

    Args:
        plan: The plan to extend
        item: An artist, an album, or a track
    """
    for name, values in item.extras.items():
        if name in TAG_FIELDS:
            for tag in values:
                plan.clear_tags[(item.item_type, name, tag)].append(item.row_id)
        else:
            plan.clear_values[(item.item_type, name)].append(item.row_id)


# The rows of the report that count the calls of a fill, by item type, for the dates, the genres, and the sort titles.
DATE_ROWS = {TRACK_TYPE: "track_date", ALBUM_TYPE: "album_date"}
GENRE_ROWS = {ARTIST_TYPE: "artist_genres", ALBUM_TYPE: "album_genres", TRACK_TYPE: "track_genres"}
# The rows of the report for the disc number, the track number, and the title of a track.
DISC_ROW = "track_disc"
TRACK_NUMBER_ROW = "track_number"
TRACK_TITLE_ROW = "track_title"
SORT_TITLE_ROWS = {item_type: f"sort_title_{name}" for item_type, name in TYPE_NAMES.items()}
# The names of the clear rows of the report, in the order of the report.
CLEAR_ROWS = [f"clear_{name}" for name in dict.fromkeys(CLEAR_NAMES.values()) if name != "picture"] + ["clear_picture"]


def fill_counts(plan: FillPlan) -> dict[str, int]:
    """Count the items that a fill plan changes, for each row of the report.

    An item is counted once for each row, however many calls it needs. A row with no item is not in the result.

    Args:
        plan: The calls of a fill

    Returns:
        The count of each row: track_disc, track_number, track_title, track_date, album_date, the genre rows,
        track_artist, the sort title rows, lock, unlock, and clear_<name>
    """
    sets: dict[str, set[tuple[int, int]]] = collections.defaultdict(set)
    for row_name, groups in ((DISC_ROW, plan.discs), (TRACK_NUMBER_ROW, plan.track_numbers), (TRACK_TITLE_ROW, plan.track_titles)):
        for ids in groups.values():
            sets[row_name].update((TRACK_TYPE, row_id) for row_id in ids)
    for (item_type, _), ids in plan.dates.items():
        sets[DATE_ROWS[item_type]].update((item_type, row_id) for row_id in ids)
    for (item_type, _), ids in plan.genres.items():
        sets[GENRE_ROWS[item_type]].update((item_type, row_id) for row_id in ids)
    for item_type, _, ids in plan.genres_removed:
        sets[GENRE_ROWS[item_type]].update((item_type, row_id) for row_id in ids)
    for ids in plan.track_artists.values():
        sets["track_artist"].update((TRACK_TYPE, row_id) for row_id in ids)
    for item_type, row_id, _ in plan.sort_titles:
        sets[SORT_TITLE_ROWS[item_type]].add((item_type, row_id))
    for item_type, ids in plan.locks.items():
        sets["lock"].update((item_type, row_id) for row_id in ids)
    for (item_type, _), ids in plan.unlocks.items():
        sets["unlock"].update((item_type, row_id) for row_id in ids)
    for (item_type, name), ids in plan.clear_values.items():
        sets[f"clear_{CLEAR_NAMES[name]}"].update((item_type, row_id) for row_id in ids)
    for (item_type, name, _), ids in plan.clear_tags.items():
        sets[f"clear_{CLEAR_NAMES[name]}"].update((item_type, row_id) for row_id in ids)
    return {name: len(items) for name, items in sets.items() if items}


def plan_genres(plan: FillPlan, item: PlexItem, want: list[str], lock_fields: bool = True) -> None:
    """Add the calls that make the genres of an item equal to the wanted list, and lock them (with locks on).

    Args:
        plan: The plan to extend
        item: An artist, an album, or a track
        want: The wanted genres, in order
        lock_fields: False when the genres need no lock
    """
    if item.genres == want and (not lock_fields or is_locked(item, ["genre"])):
        return
    for genre in item.genres:
        if genre not in want:
            plan.genres_removed.append((item.item_type, genre, [item.row_id]))
    if want:
        plan.genres[(item.item_type, tuple(want))].append(item.row_id)


def apply_fill(
    client: PlexClient, section: int, plan: FillPlan, progress: Optional[Callable[[int], None]] = None
) -> int:
    """Send the calls of a plan to the test server.

    Args:
        client: The client of the test server
        section: The Plex section id
        plan: The calls to send
        progress: A function that is called with 1 after each call (default: none)

    Returns:
        The number of calls sent
    """
    sent = 0

    def tick() -> None:
        if progress is not None:
            progress(1)

    def batches(ids: list[int]):
        for start in range(0, len(ids), BATCH_SIZE):
            yield ids[start:start + BATCH_SIZE]

    # The titles are sent before the sort titles, so a sort title is the last word on a changed title.
    # sorted() cannot compare None with a number, so the discs are sorted with the empty disc first.
    for disc, ids in sorted(plan.discs.items(), key=lambda pair: (pair[0] is not None, pair[0] or 0)):
        for batch in batches(ids):
            client.set_disc(section, batch, disc)
            sent += 1
            tick()
    for number, ids in sorted(plan.track_numbers.items()):
        for batch in batches(ids):
            client.set_track_number(section, batch, number)
            sent += 1
            tick()
    for title, ids in sorted(plan.track_titles.items()):
        for batch in batches(ids):
            client.set_track_title(section, batch, title)
            sent += 1
            tick()
    for item_type, genre, ids in plan.genres_removed:
        for batch in batches(ids):
            client.remove_genre(section, item_type, batch, genre)
            sent += 1
            tick()
    for (item_type, date), ids in sorted(plan.dates.items()):
        for batch in batches(ids):
            client.set_date(section, item_type, batch, date)
            sent += 1
            tick()
    for (item_type, genres), ids in sorted(plan.genres.items()):
        for batch in batches(ids):
            client.set_genres(section, item_type, batch, list(genres))
            sent += 1
            tick()
    for artist, ids in sorted(plan.track_artists.items()):
        for batch in batches(ids):
            client.set_track_artist(section, batch, artist)
            sent += 1
            tick()
    for item_type, row_id, text in plan.sort_titles:
        client.set_sort_title(section, item_type, row_id, text)
        sent += 1
        tick()
    for item_type, ids in plan.locks.items():
        fields = {f"{name}.locked": 1 for name in READ_FIELDS[item_type] + EMPTY_FIELDS + ["titleSort"]}
        for batch in batches(ids):
            client.edit_items(section, item_type, batch, fields)
            sent += 1
            tick()
    for (item_type, name), ids in sorted(plan.clear_values.items()):
        for batch in batches(ids):
            client.clear_value(section, item_type, batch, name)
            sent += 1
            tick()
    for (item_type, name, tag), ids in sorted(plan.clear_tags.items()):
        for batch in batches(ids):
            client.remove_tag(section, item_type, batch, name, tag)
            sent += 1
            tick()
    # The unlocks go last, so that no later call locks a field again.
    for (item_type, names), ids in sorted(plan.unlocks.items()):
        fields = {f"{name}.locked": 0 for name in names}
        for batch in batches(ids):
            client.edit_items(section, item_type, batch, fields)
            sent += 1
            tick()
    return sent
