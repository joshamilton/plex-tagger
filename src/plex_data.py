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
import sqlite3
import unicodedata
from pathlib import Path

# Local imports
from plex_tagger_helper import (
    DATABASE_FILES,
    check_database,
    copy_and_check,
    open_database,
)

################################################################################
### Constants
################################################################################

LIBRARIES = ["lossless", "lossy"]

# The name of the working copy of the catalog database of each library.
CATALOG_COPY_NAMES = {"lossless": "lossless_catalog.db", "lossy": "lossy_catalog.db"}

# The folder name of each library in the paths of Plex (/volume1/TheLibrary/Audio/<name>/)
# and of the catalog (/music/<name>/).
LIBRARY_FOLDER_NAMES = {"lossless": "Lossless", "lossy": "Lossy"}
PATH_PREFIXES = ["/volume1/TheLibrary/Audio/", "/music/"]

# The type number that Plex gives to a music library.
MUSIC_SECTION_TYPE = 8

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
        sources: The source file of each database, by key: "library", "blobs",
            "lossless_catalog", and "lossy_catalog"
        data_dir: Folder for the working copies of the Plex databases
        catalog_dir: Folder for the working copies of the catalog databases

    Returns:
        The paths of the working copies, by key: "library", "blobs",
        "lossless_catalog", and "lossy_catalog"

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
    for library, file_name in CATALOG_COPY_NAMES.items():
        key = f"{library}_catalog"
        copies[key] = catalog_dir / file_name
        copy_and_check(sources[key], copies[key], check_catalog)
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
