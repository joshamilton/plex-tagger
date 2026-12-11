#!/usr/bin/env python
################################################################################
### plex_tagger_helper.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Shared functions for the plex-tagger scripts: logging, opening a database,
### listing tables, and writing CSV values.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import logging
import sqlite3
import sys
from pathlib import Path
from typing import Optional

################################################################################
### Constants
################################################################################

LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

# Default folders and file names. The two databases are named by their short
# label, which is used in output file names.
DEFAULT_SOURCE_DIR = Path(
    "/Volumes/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases"
)
DEFAULT_DATA_DIR = Path("data") / "plex_db"
DATABASE_FILES = {
    "library": "com.plexapp.plugins.library.db",
    "blobs": "com.plexapp.plugins.library.blobs.db",
}

# Number format for CSV files: at most 15 significant digits, so Excel does
# not read long numbers as text.
CSV_FLOAT_FORMAT = "%.15g"

logger = logging.getLogger(__name__)

################################################################################
### Logging configuration
################################################################################

def setup_logging(log_level: str = "INFO", log_file: Optional[Path] = None) -> None:
    """Configure logging for the script.

    Each run starts a new log file, so the log holds only the latest run.

    Args:
        log_level: Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
        log_file: Path to the log file, or None for logging to stderr only
    """
    handlers: list[logging.Handler] = []
    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, mode="w"))
        # Also show warnings and errors in the terminal.
        console = logging.StreamHandler(sys.stderr)
        console.setLevel(logging.WARNING)
        handlers.append(console)

    logging.basicConfig(
        level=getattr(logging, log_level.upper()),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers if handlers else [logging.StreamHandler(sys.stderr)],
    )

################################################################################
### Database functions
################################################################################

def compare_icu_root(first: str, second: str) -> int:
    """Compare two texts, ignoring case. Stand-in for the ICU collation icu_root.

    Args:
        first: First text
        second: Second text

    Returns:
        -1, 0, or 1
    """
    a, b = first.casefold(), second.casefold()
    return (a > b) - (a < b)


def open_database(path: Path) -> sqlite3.Connection:
    """Open a SQLite database file read-only.

    The copy is opened as immutable, so SQLite does not look for or create
    the -wal and -shm files, and cannot change the file.

    Args:
        path: Path to the database file

    Returns:
        An open read-only connection

    Raises:
        FileNotFoundError: If the file does not exist
    """
    if not path.exists():
        raise FileNotFoundError(f"Database file not found: {path}")
    connection = sqlite3.connect(f"file:{path.resolve()}?mode=ro&immutable=1", uri=True)
    # Return text that is not valid UTF-8 as bytes instead of failing.
    connection.text_factory = lambda raw: raw.decode("utf-8", errors="replace")
    # Plex indexes use the collation icu_root, which standard SQLite lacks.
    # This stand-in compares text without regard to case. It is only close to
    # the real ICU order, so do not use it to verify the order of an index.
    connection.create_collation("icu_root", compare_icu_root)
    return connection


def list_tables(connection: sqlite3.Connection) -> list[dict]:
    """List every table in a database, with its type and SQL.

    Args:
        connection: An open connection

    Returns:
        One dict per table (name, sql), sorted by name. Views are not included.
    """
    rows = connection.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name"
    ).fetchall()
    return [{"name": name, "sql": sql} for name, sql in rows]


def quote_identifier(name: str) -> str:
    """Quote a table or column name for use in SQL.

    Args:
        name: The name

    Returns:
        The name in double quotes, with inner double quotes doubled
    """
    return '"' + name.replace('"', '""') + '"'


def find_fts_tables(tables: list[dict]) -> tuple[set[str], set[str]]:
    """Find the full-text search tables and their shadow tables.

    A full-text virtual table is declared with "CREATE VIRTUAL TABLE ... USING
    fts". SQLite stores its data in shadow tables named <virtual>_<suffix>.

    Args:
        tables: The result of list_tables()

    Returns:
        A pair of sets: the virtual table names, and the shadow table names
    """
    virtual = {
        t["name"]
        for t in tables
        if t["sql"] and "CREATE VIRTUAL TABLE" in t["sql"].upper() and "USING FTS" in t["sql"].upper()
    }
    shadow = {
        t["name"]
        for t in tables
        if t["name"] not in virtual and any(t["name"].startswith(v + "_") for v in virtual)
    }
    return virtual, shadow

################################################################################
### CSV functions
################################################################################

# First bytes of a file, and the kind of data they show.
MAGIC_BYTES = [
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"SQLite format 3\x00", "sqlite"),
    (b"\x1f\x8b", "gzip"),
    (b"PK\x03\x04", "zip"),
    (b"<?xml", "xml"),
    (b"bplist00", "binary plist"),
]


def blob_kind(data: bytes) -> str:
    """Name the kind of data in a BLOB from its first bytes.

    Args:
        data: The BLOB content

    Returns:
        A short name such as png, jpeg, gzip, xml, json, text, or unknown
    """
    if not data:
        return "empty"
    for prefix, kind in MAGIC_BYTES:
        if data.startswith(prefix):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    stripped = data[:64].lstrip()
    if stripped[:1] in (b"{", b"["):
        return "json"
    try:
        data[:512].decode("utf-8")
        return "text"
    except UnicodeDecodeError:
        return "unknown"


def format_blob(data: bytes) -> str:
    """Write a BLOB as text for a CSV cell: its size and its first 32 bytes in hex.

    Args:
        data: The BLOB content

    Returns:
        Text such as "<BLOB 48213 bytes: 89504e47...>"
    """
    return f"<BLOB {len(data)} bytes: {data[:32].hex()}>"


def format_csv_value(value: object) -> object:
    """Convert one SQLite value to a value for the CSV writer.

    Floats get at most 15 significant digits. BLOBs are written by format_blob().
    None is written as an empty cell.

    Args:
        value: A value read from SQLite

    Returns:
        The value to write
    """
    if value is None:
        return ""
    if isinstance(value, float):
        return CSV_FLOAT_FORMAT % value
    if isinstance(value, bytes):
        return format_blob(value)
    return value
