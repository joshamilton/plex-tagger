#!/usr/bin/env python
################################################################################
### plex_tagger_helper.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Shared functions for the plex-tagger scripts: logging, the numbered progress
### bars of a run, opening a database, copying and checking a database, listing
### tables, and writing CSV values.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import contextlib
import logging
import sqlite3
import sys
from pathlib import Path
from typing import Callable, Iterator, Optional

# Third-party imports
from tqdm import tqdm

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

# The default source of each Plex database that plex_tagger.py copies, the name of
# the catalog in the library folder (--dir), and the folder for the local copy of
# the catalog.
DEFAULT_PLEX_LIBRARY_DB = DEFAULT_SOURCE_DIR / DATABASE_FILES["library"]
DEFAULT_PLEX_BLOBS_DB = DEFAULT_SOURCE_DIR / DATABASE_FILES["blobs"]
CATALOG_FILE_NAME = "catalog.db"
DEFAULT_CATALOG_DIR = Path("data") / "catalogs"

# Size of one block when a file is copied.
CHUNK_BYTES = 8 * 1024 * 1024

# Number format for CSV files: at most 15 significant digits, so Excel does
# not read long numbers as text.
CSV_FLOAT_FORMAT = "%.15g"

# Progress bars: the width of the description column and of the bar, and the
# unit of a bar that counts bytes.
DESCRIPTION_WIDTH = 54
BAR_WIDTH = 20
BYTE_UNIT = "B"

# The numbers of the steps of the run that is going on. total is N, the number of steps that the run is
# expected to show (0 when no run has started), and shown is the number of steps that were numbered so far.
STEPS = {"total": 0, "shown": 0}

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
        # The terminal shows the numbered steps (the progress bars) and the errors that stop a run. Warnings and
        # notices go to the log only, so that they do not break into the line of a bar.
        console = logging.StreamHandler(sys.stderr)
        console.setLevel(logging.ERROR)
        console.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        handlers.append(console)

    logging.basicConfig(
        level=getattr(logging, log_level.upper()),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers if handlers else [logging.StreamHandler(sys.stderr)],
    )

################################################################################
### Progress bars and the numbers of the steps
################################################################################

def start_steps(total: int) -> None:
    """Start the numbering of a run.

    Every bar and every one-line note of the run is one step. The next step is step 1 of total.

    Args:
        total: N, the number of steps that the run is expected to show (0 for no numbering)
    """
    STEPS["total"] = total
    STEPS["shown"] = 0


def steps_shown() -> int:
    """Give the number of steps that were numbered since start_steps."""
    return STEPS["shown"]


def check_step_count() -> bool:
    """Compare the number of steps shown with N, and write a warning to the log when they differ.

    Returns:
        True when the numbers are equal, or when no run was started
    """
    if not STEPS["total"] or STEPS["shown"] == STEPS["total"]:
        return True
    logger.warning(f"The run showed {STEPS['shown']} step(s), and {STEPS['total']} were expected")
    return False


def next_step(description: str) -> str:
    """Number the next step, and write the log line that starts it.

    This is the one place where steps are numbered.

    Args:
        description: What the step does (the same text as the bar)

    Returns:
        The label of the step, for example "Step 12 of 30", or an empty text when no run was started
    """
    if not STEPS["total"]:
        return ""
    STEPS["shown"] += 1
    label = f"Step {STEPS['shown']} of {STEPS['total']}"
    logger.info(f"{label}: {description}")
    return label


def format_description(label: str, description: str) -> str:
    """Write the left part of a bar: the label and the description, each padded to a fixed width.

    Args:
        label: The label of the step (empty for no numbering)
        description: What the step does

    Returns:
        The text in front of the bar
    """
    width = len(f"Step {STEPS['total']} of {STEPS['total']}") + 2 if STEPS["total"] else 0
    # At least one space stays between the description and the bar, also for a long description.
    return label.ljust(width) + description.ljust(DESCRIPTION_WIDTH - 1) + " "


def progress_bar(
    label: str, description: str, total: Optional[int] = None, unit: str = "item", disable: Optional[bool] = None
) -> tqdm:
    """Make the progress bar of one step. Every bar of the utility looks the same.

    The bar shows the label, the description, the percentage, a bar, the count with its unit, the time used,
    the time left, and the rate. A bar without a total shows the time used only. The bar stays on the screen
    when it ends. The default of disable (None) turns the bar off when the output is not a terminal.

    Args:
        label: The label of the step, for example "Step 12 of 30"
        description: What the step does
        total: The number of units, or None when the length is not known
        unit: The unit of the bar, singular (a bar of the unit "B" counts bytes)
        disable: True or False to force the bar off or on, None to follow the terminal

    Returns:
        The bar. Call update(n) when n units are done.
    """
    text = format_description(label, description)
    if total is None:
        return tqdm(total=None, desc=text, bar_format="{desc}{elapsed}", leave=True, disable=disable)
    bar = "{percentage:3.0f}%|{bar:" + str(BAR_WIDTH) + "}| {n_fmt}/{total_fmt}"
    timing = "[{elapsed}<{remaining}, {rate_fmt}]"
    if unit == BYTE_UNIT:
        return tqdm(
            total=total, desc=text, bar_format=f"{{desc}}{bar} {timing}", unit=BYTE_UNIT, unit_scale=True,
            unit_divisor=1024, leave=True, disable=disable,
        )
    return tqdm(
        total=total, desc=text, bar_format=f"{{desc}}{bar} {unit}s {timing}", unit=f" {unit}", leave=True,
        disable=disable,
    )


def step_bar(description: str, total: Optional[int] = None, unit: str = "item") -> tqdm:
    """Number the next step and make its progress bar.

    Args:
        description: What the step does
        total: The number of units, or None when the length is not known (the bar shows the time used)
        unit: The unit of the bar, singular

    Returns:
        The bar
    """
    return progress_bar(next_step(description), description, total, unit)


def step_note(description: str, message: str) -> None:
    """Number the next step that has nothing to do, and show one line in place of a bar.

    The line is shown only when the output is a terminal. The log always has it.

    Args:
        description: What the step would do
        message: Why it does nothing, for example "none to merge"
    """
    label = next_step(description)
    logger.info(f"{description}: {message}")
    if sys.stderr.isatty():
        tqdm.write(format_description(label, description) + message, file=sys.stderr)


def show_notice(message: str, log: Optional[logging.Logger] = None) -> None:
    """Write one line to the log. The terminal shows only the numbered steps, so the line is not shown there.

    Use it for a wait that makes no progress by itself, so that the log says what the run is doing.

    Args:
        message: The text of the line
        log: The logger of the module that writes the line (default: the logger of this module)
    """
    (log or logger).info(message)


@contextlib.contextmanager
def step_or_note(description: str, total: int, unit: str, note: str) -> Iterator[Optional[tqdm]]:
    """Make one numbered step: a bar when there is something to do, a one-line note when there is not.

    The bar is set to its total when the step ends without an error.

    Args:
        description: What the step does
        total: The number of units of work (0 for none)
        unit: The unit of the bar, singular
        note: The text of the line when total is 0, for example "none to merge"

    Yields:
        The bar, or None when there is nothing to do
    """
    if total:
        with step_bar(description, total, unit) as bar:
            yield bar
            complete_bar(bar)
    else:
        step_note(description, note)
        yield None


def complete_bar(bar: tqdm) -> None:
    """Set the bar of a step that has ended to its total, so that the finished step shows 100%.

    Args:
        bar: A bar from progress_bar or step_bar
    """
    if bar.total is not None and bar.n != bar.total:
        bar.n = bar.total
        bar.refresh()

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
### Copy and check functions
################################################################################

def copy_blocks(reader, writer, progress: Callable[[int], None]) -> None:
    """Copy the content of one open file to another, one block at a time.

    Args:
        reader: The file to read (open for binary reading)
        writer: The file to write (open for binary writing)
        progress: A function that is called with the number of bytes of each block after it is written
    """
    while chunk := reader.read(CHUNK_BYTES):
        writer.write(chunk)
        progress(len(chunk))


def copy_file(
    source: Path, dest: Path, description: Optional[str] = None, progress: Optional[Callable[[int], None]] = None
) -> None:
    """Copy a file in large chunks, with a progress bar in bytes.

    The copy goes to a temporary name first, so a stopped run never leaves a
    partial file under the final name. A copy that fails removes its temporary file.

    Args:
        source: The file to read
        dest: The final path of the copy
        description: The text of the bar (default: "Copying <name of the source>")
        progress: A function that is called with the number of bytes of each block. By default the copy
            makes its own bar, which is one numbered step. A caller that copies several files in one step
            makes the bar itself and passes its update function.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    temporary = dest.with_name(dest.name + ".part")
    try:
        with source.open("rb") as reader, temporary.open("wb") as writer:
            if progress is not None:
                copy_blocks(reader, writer, progress)
            else:
                with step_bar(description or f"Copying {source.name}", source.stat().st_size, BYTE_UNIT) as bar:
                    copy_blocks(reader, writer, bar.update)
                    complete_bar(bar)
    except BaseException:
        # A stopped copy leaves no partial file, also in a library folder that holds the music.
        temporary.unlink(missing_ok=True)
        raise
    temporary.replace(dest)


def check_database(path: Path) -> bool:
    """Check that a Plex database copy is complete and readable.

    PRAGMA quick_check cannot be used. Plex indexes use a collation (icu_root)
    and full-text tokenizers that standard SQLite does not have, so SQLite
    cannot verify them. Instead this check confirms that:
    1. the file size equals the page count times the page size, so the copy is
       not cut short, and
    2. every ordinary table (not virtual) can be read from first row to last.

    Args:
        path: The database file

    Returns:
        True if both checks pass
    """
    try:
        connection = open_database(path)
        try:
            page_count = connection.execute("PRAGMA page_count").fetchone()[0]
            page_size = connection.execute("PRAGMA page_size").fetchone()[0]
            if page_count * page_size != path.stat().st_size:
                logger.warning(
                    f"{path.name}: file size {path.stat().st_size} does not match "
                    f"{page_count} pages of {page_size} bytes"
                )
                return False
            tables = [
                name
                for name, sql in connection.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
                if not (sql and "CREATE VIRTUAL TABLE" in sql.upper())
            ]
            with step_bar(f"Checking {path.name}", len(tables), "table") as bar:
                for name in tables:
                    # Reading every row, with the table's own B-tree, fails on a damaged page.
                    connection.execute(f"SELECT COUNT(*) FROM (SELECT * FROM {quote_identifier(name)})").fetchone()
                    bar.update(1)
        finally:
            connection.close()
    except sqlite3.DatabaseError as e:
        logger.warning(f"Check failed for {path.name}: {e}")
        return False
    return True


def copy_and_check(source: Path, dest: Path, check: Callable[[Path], bool]) -> None:
    """Copy one file, replacing the old copy, and check the new copy.

    A copy that fails its check is deleted. There is no fallback to an older
    copy.

    Args:
        source: The file to read
        dest: The final path of the copy
        check: A function that returns True when a copy is complete and readable

    Raises:
        FileNotFoundError: If the source file does not exist
        ValueError: If the copy fails its check
    """
    if not source.exists():
        raise FileNotFoundError(f"Source file not found: {source}")
    logger.info(f"Copying {source} -> {dest}")
    copy_file(source, dest)
    if dest.stat().st_size != source.stat().st_size:
        # A live file can grow while it is copied, so this is a warning.
        logger.warning(f"Size differs: source {source.stat().st_size} bytes, copy {dest.stat().st_size} bytes")
    if not check(dest):
        dest.unlink(missing_ok=True)
        raise ValueError(f"The copy {dest} failed its check and was deleted")
    logger.info(f"Check passed for {dest} ({dest.stat().st_size:,} bytes)")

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
