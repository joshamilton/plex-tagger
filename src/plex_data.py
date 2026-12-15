#!/usr/bin/env python
################################################################################
### plex_data.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Data access for plex_tagger.py: the copy of the newest databases, read-only
### access to the working copies, the library section ids, and the paths that
### link a Plex track to its catalog row.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import logging
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# Third-party imports
import yaml

# Local imports
from plex_tagger_helper import (
    CATALOG_FILE_NAME,
    DATABASE_FILES,
    check_database,
    copy_and_check,
    open_database,
)

################################################################################
### Constants
################################################################################

LIBRARIES = ["lossless", "lossy"]

# The folder name of each library in the paths of Plex (/volume1/TheLibrary/Audio/<name>/)
# and of the catalog (/music/<name>/).
LIBRARY_FOLDER_NAMES = {"lossless": "Lossless", "lossy": "Lossy"}
PATH_PREFIXES = ["/volume1/TheLibrary/Audio/", "/music/"]

# The type number that Plex gives to a music library.
MUSIC_SECTION_TYPE = 8

# The folder of the disc of a multi-disc album: "Disc 1", "Disc 02".
DISC_FOLDER = re.compile(r"^Disc \d+$")

logger = logging.getLogger(__name__)

################################################################################
### Copy functions
################################################################################

def check_catalog(path: Path) -> bool:
    """Check that a catalog database copy opens and its tracks table can be read.

    Args:
        path: The catalog database file

    Returns:
        True if the check passes
    """
    try:
        connection = open_database(path)
        try:
            connection.execute("SELECT COUNT(*) FROM tracks").fetchone()
        finally:
            connection.close()
    except sqlite3.DatabaseError as e:
        logger.warning(f"Check failed for {path.name}: {e}")
        return False
    return True


def prepare_copies(sources: dict[str, Path], data_dir: Path, catalog_dir: Path) -> dict[str, Path]:
    """Copy the newest databases to the working folders, and check each copy.

    Every file is copied every time. The sources are only read.

    Args:
        sources: The source file of each database, by key: "library", "blobs", and "catalog"
        data_dir: Folder for the working copies of the Plex databases
        catalog_dir: Folder for the working copy of the catalog database

    Returns:
        The paths of the working copies, by key: "library", "blobs", and "catalog"

    Raises:
        FileNotFoundError: If a source file is missing
        ValueError: If a copy fails its check
    """
    # Check every source first, so that a missing file stops the run before any copy.
    for source in sources.values():
        if not source.exists():
            raise FileNotFoundError(f"Source file not found: {source}")

    copies: dict[str, Path] = {}
    for label, file_name in DATABASE_FILES.items():
        copies[label] = data_dir / file_name
        copy_and_check(sources[label], copies[label], check_database)
    copies["catalog"] = catalog_dir / CATALOG_FILE_NAME
    copy_and_check(sources["catalog"], copies["catalog"], check_catalog)
    return copies

################################################################################
### Read-only access functions
################################################################################

def open_library_database(path: Path) -> sqlite3.Connection:
    """Open the working copy of the Plex library database, read-only.

    Args:
        path: The working copy

    Returns:
        An open read-only connection

    Raises:
        FileNotFoundError: If the file does not exist
    """
    return open_database(path)


def open_catalog(path: Path) -> sqlite3.Connection:
    """Open the working copy of a catalog database, read-only.

    Args:
        path: The working copy

    Returns:
        An open read-only connection

    Raises:
        FileNotFoundError: If the file does not exist
    """
    return open_database(path)


def find_library_sections(connection: sqlite3.Connection) -> dict[str, list[int]]:
    """Find the Plex section ids of the music libraries, by the folder of each.

    The ids are never fixed in the code. A music section belongs to a library
    when one of its folders is the library folder or lies below it.

    Args:
        connection: An open connection to the Plex library database

    Returns:
        The section ids for each library name ("lossless", "lossy"), sorted.
        A library that has no section has an empty list.
    """
    sections: dict[str, set[int]] = {library: set() for library in LIBRARIES}
    rows = connection.execute(
        "SELECT ls.id, sl.root_path "
        "FROM library_sections ls JOIN section_locations sl ON sl.library_section_id = ls.id "
        "WHERE ls.section_type = ?",
        (MUSIC_SECTION_TYPE,),
    ).fetchall()
    for section_id, root_path in rows:
        folder = unicodedata.normalize("NFC", root_path).rstrip("/") + "/"
        for library in LIBRARIES:
            for prefix in PATH_PREFIXES:
                library_folder = f"{prefix}{LIBRARY_FOLDER_NAMES[library]}/"
                if folder.startswith(library_folder):
                    sections[library].add(section_id)
    return {library: sorted(ids) for library, ids in sections.items()}

################################################################################
### Path functions
################################################################################

def relative_path(path: str, library: str) -> str:
    """Give the path of a file below its library folder, as NFC text.

    A Plex path starts with /volume1/TheLibrary/Audio/<Lossless or Lossy>/ and
    a catalog path with /music/<Lossless or Lossy>/. Both give the same result
    for the same file, whether the name is in NFC or NFD.

    Args:
        path: A Plex path or a catalog path
        library: "lossless" or "lossy"

    Returns:
        The path below the library folder

    Raises:
        ValueError: If the library is unknown or the path is not in that library
    """
    if library not in LIBRARY_FOLDER_NAMES:
        raise ValueError(f"Unknown library: {library}")
    normalized = unicodedata.normalize("NFC", path)
    for prefix in PATH_PREFIXES:
        library_folder = f"{prefix}{LIBRARY_FOLDER_NAMES[library]}/"
        if normalized.startswith(library_folder):
            return normalized[len(library_folder):]
    raise ValueError(f"Path is not in the {library} library: {path}")

def relative_folder(path: str, library: str) -> str:
    """Give a folder below its library folder, as NFC text without a closing slash.

    Args:
        path: A Plex folder (/volume1/TheLibrary/Audio/<Lossless or Lossy>/...) or a catalog folder
        library: "lossless" or "lossy"

    Returns:
        The folder below the library folder. The library folder itself gives an empty text.

    Raises:
        ValueError: If the library is unknown or the folder is not in that library
    """
    return relative_path(unicodedata.normalize("NFC", path).rstrip("/") + "/", library).rstrip("/")


def plex_folder(relative: str, library: str) -> str:
    """Give the absolute Plex path of a folder below a library folder.

    Args:
        relative: The folder below the library folder
        library: "lossless" or "lossy"

    Returns:
        The path, for example /volume1/TheLibrary/Audio/Lossless/Jazz/Hard Bop
    """
    return f"{PATH_PREFIXES[0]}{LIBRARY_FOLDER_NAMES[library]}/{relative}".rstrip("/")


def album_folder(relative: str) -> str:
    """Give the album folder of a file path below the library folder.

    The album folder is the folder of the file. When that folder is a disc folder
    ("Disc 2"), it is the folder above it.

    Args:
        relative: The path of an audio file below the library folder

    Returns:
        The album folder below the library folder
    """
    folder = relative.rpartition("/")[0]
    parent, _, name = folder.rpartition("/")
    return parent if DISC_FOLDER.match(name) else folder


def is_below(relative: str, folder: str) -> bool:
    """Say whether a path lies below a folder (both below the library folder).

    Args:
        relative: The path of a file or folder
        folder: The folder. An empty text is the library folder itself.

    Returns:
        True if the path is the folder or lies below it
    """
    return not folder or relative == folder or relative.startswith(folder + "/")

################################################################################
### Catalog functions
################################################################################

@dataclass(frozen=True)
class CatalogTrack:
    """One audio file of a catalog. Every text is NFC, and a missing tag is an empty text.

    Attributes:
        path: The path of the file below the library folder
        artist: The ARTIST tag
        album_artist: The ALBUMARTIST tag
        album: The ALBUM tag
        title: The TITLE tag
        date: The DATE tag
        genre: The GENRE tag
        track_number: The TRACKNUMBER tag
        disc_number: The DISCNUMBER tag
    """

    path: str
    artist: str
    album_artist: str
    album: str
    title: str
    date: str
    genre: str
    track_number: str
    disc_number: str

    @property
    def album_folder(self) -> str:
        """The album folder below the library folder."""
        return album_folder(self.path)

    @property
    def artist_row(self) -> str:
        """The name of the artist row in Plex: ALBUMARTIST, else ARTIST."""
        return self.album_artist or self.artist

    @property
    def year(self) -> Optional[int]:
        """The year of DATE, or None when DATE is not a plain four-digit year."""
        return int(self.date) if re.fullmatch(r"\d{4}", self.date) else None

    @property
    def track_position(self) -> Optional[int]:
        """The track number as a number, or None when it is not a bare number."""
        return int(self.track_number) if re.fullmatch(r"\d+", self.track_number) else None

    @property
    def disc_position(self) -> Optional[int]:
        """The disc number as a number, or None when there is none or it is not a bare number."""
        return int(self.disc_number) if re.fullmatch(r"\d+", self.disc_number) else None


def read_catalog_tracks(
    connection: sqlite3.Connection, library: str, folders: Optional[list[str]] = None
) -> list[CatalogTrack]:
    """Read the tracks of a catalog, sorted by path.

    Args:
        connection: An open connection to the catalog of the library
        library: "lossless" or "lossy"
        folders: Plex folders (absolute) to keep, or None for the whole library

    Returns:
        The tracks that lie below one of the folders
    """
    relative_folders = None if folders is None else [relative_folder(folder, library) for folder in folders]
    tracks = []
    rows = connection.execute(
        "SELECT path, artist, album_artist, album, title, date, genre, track_number, disc_number FROM tracks"
    )
    for row in rows:
        values = [unicodedata.normalize("NFC", value) if value else "" for value in row]
        try:
            values[0] = relative_path(values[0], library)
        except ValueError:
            continue
        if relative_folders is not None and not any(is_below(values[0], folder) for folder in relative_folders):
            continue
        tracks.append(CatalogTrack(*values))
    tracks.sort(key=lambda track: track.path)
    return tracks

################################################################################
### Config file of extra library folders
################################################################################

def read_extra_folders(path: Path) -> dict[str, list[str]]:
    """Read the YAML file of the folders that the scan skips (they start with a dot).

    The file has the keys "lossless" and "lossy". Each holds a list of absolute Plex folders.

    Args:
        path: The YAML file

    Returns:
        The folders of each library, as NFC text without a closing slash

    Raises:
        FileNotFoundError: If the file does not exist
        ValueError: If the file is not valid YAML or does not have the form above
    """
    if not path.is_file():
        raise FileNotFoundError(f"Config file of extra library folders not found: {path}")
    try:
        content = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ValueError(f"{path} is not valid YAML: {e}") from None
    content = {} if content is None else content
    if not isinstance(content, dict) or set(content) - set(LIBRARIES):
        raise ValueError(f"{path} must be a mapping with the keys {' and '.join(LIBRARIES)} only")
    folders = {}
    for library in LIBRARIES:
        entries = content.get(library) or []
        if not isinstance(entries, list) or not all(isinstance(entry, str) and entry for entry in entries):
            raise ValueError(f"{path}: {library} must be a list of folder paths")
        folders[library] = [unicodedata.normalize("NFC", entry).rstrip("/") for entry in entries]
    return folders


def check_extra_folders(folders: list[str], library: str, tracks: list[CatalogTrack]) -> None:
    """Stop unless every extra folder is below its library folder and holds a catalog track.

    Args:
        folders: The extra Plex folders of one library
        library: "lossless" or "lossy"
        tracks: All the catalog tracks of the library

    Raises:
        ValueError: If a folder is not below the library folder, is the library folder, or holds no catalog track
    """
    for folder in folders:
        relative = relative_folder(folder, library)
        if not relative:
            raise ValueError(f"The extra folder {folder} is the {library} library folder itself")
        if not any(is_below(track.path, relative) for track in tracks):
            raise ValueError(f"The catalog of the {library} library has no track below the extra folder {folder}")


@dataclass(frozen=True)
class TestSet:
    """A set of folders for a test on real files (the option --test-set).

    Attributes:
        name: The name of the set, used in the name of the test library
        library: "lossless" or "lossy"
        folders: The absolute Plex folders of the set
    """

    __test__ = False  # A name that starts with Test is not a test class for pytest.

    name: str
    library: str
    folders: list[str]


def read_test_set(path: Path) -> TestSet:
    """Read the YAML file of a test set: the keys name, library, and folders.

    Args:
        path: The YAML file

    Returns:
        The test set. The folders are NFC text without a closing slash.

    Raises:
        FileNotFoundError: If the file does not exist
        ValueError: If the file is not valid YAML, lacks a key, or names a folder outside its library
    """
    if not path.is_file():
        raise FileNotFoundError(f"Test set file not found: {path}")
    try:
        content = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ValueError(f"{path} is not valid YAML: {e}") from None
    if not isinstance(content, dict) or set(content) != {"name", "library", "folders"}:
        raise ValueError(f"{path} must be a mapping with the keys name, library, and folders")
    name, library, folders = content["name"], content["library"], content["folders"]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError(f"{path}: name must be letters, digits, hyphens, and underscores")
    if library not in LIBRARIES:
        raise ValueError(f"{path}: library must be one of {', '.join(LIBRARIES)}")
    if not isinstance(folders, list) or not folders or not all(isinstance(folder, str) and folder for folder in folders):
        raise ValueError(f"{path}: folders must be a list of folder paths")
    cleaned = [unicodedata.normalize("NFC", folder).rstrip("/") for folder in folders]
    for folder in cleaned:
        if not relative_folder(folder, library):
            raise ValueError(f"{path}: {folder} is the library folder itself")
    return TestSet(name, library, cleaned)
