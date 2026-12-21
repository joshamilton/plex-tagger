#!/usr/bin/env python
################################################################################
### library_compare.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The comparison of a Plex music library with its catalog. It holds three
### things. The values that Plex must hold, built from the catalog (the standards
### of music-tagger). The state that Plex holds, read from a database file or
### from the API of the test server. And the differences, which are reported as
### findings (the checks of a run).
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
from plex_api import ALBUM_TYPE, ARTIST_TYPE, TRACK_TYPE, PlexClient
from plex_data import DISC_FOLDER, CatalogTrack, relative_path

################################################################################
### Constants
################################################################################

TYPE_NAMES = {ARTIST_TYPE: "artist", ALBUM_TYPE: "album", TRACK_TYPE: "track"}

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
        guid: The guid (read from the database only)
        hash: The hash (read from the database only)
        user_fields: The text of the locks, for example "lockedFields=1|2" (read from the database only)
        tags_genre: The text copy of the genres, separated by | (read from the database only)
        added_at: The time of addition, in seconds since 1970 (read from the database only)
        date_seconds: The date as Plex stores it, in seconds since 1970, or None (read from the database only)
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
    guid: str = ""
    hash: str = ""
    user_fields: str = ""
    tags_genre: str = ""
    added_at: Optional[int] = None
    date_seconds: Optional[int] = None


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
        "originally_available_at, original_title, guid, hash, user_fields, tags_genre, added_at, "
        + ", ".join(columns) + " "
        "FROM metadata_items WHERE library_section_id = ? AND metadata_type IN (8, 9, 10) AND deleted_at IS NULL"
    )
    for row in connection.execute(query, (section,)):
        row_id, item_type, parent_id, title, title_sort, index, disc, year, date, original = row[:10]
        guid, item_hash, user_fields, tags_genre, added_at = row[10:15]
        item = PlexItem(
            row_id, item_type, parent_id or 0, title or "", title_sort or "", index, disc, year,
            date_text(date), original or "", genres.get(row_id, []), guid=guid or "", hash=item_hash or "",
            user_fields=user_fields or "", tags_genre=tags_genre or "", added_at=added_at, date_seconds=date,
        )
        values = dict(zip(columns, row[15:]))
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
### Compare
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
