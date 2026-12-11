#!/usr/bin/env python
################################################################################
### 01_copy_databases.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Copy the Plex library and blobs databases from the NAS to a local folder,
### and check each copy.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import argparse
import logging
import os
import sqlite3
import sys
from pathlib import Path
from typing import Optional

# Third-party imports
from tqdm import tqdm

# Local imports
from plex_tagger_helper import (
    DATABASE_FILES,
    DEFAULT_DATA_DIR,
    DEFAULT_SOURCE_DIR,
    LOG_LEVELS,
    open_database,
    quote_identifier,
    setup_logging,
)

################################################################################
### Constants
################################################################################

CHUNK_BYTES = 8 * 1024 * 1024

logger = logging.getLogger(__name__)

################################################################################
### Command-line arguments
################################################################################

def parse_arguments() -> argparse.Namespace:
    """Parse command-line arguments.

    argparse exits with status 2 when the arguments are invalid.

    Returns:
        Parsed arguments namespace.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Copy the Plex library and blobs databases from the NAS to a local folder, "
            "then check each copy. Only the .db files are copied, not the -wal and -shm "
            "files, so changes Plex has not yet merged into the .db file are missing. "
            "The NAS files are only read."
        ),
        epilog="For more information, see README.md",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=DEFAULT_SOURCE_DIR,
        metavar="DIR",
        help=f"Folder that holds the Plex databases (default: {DEFAULT_SOURCE_DIR})",
    )
    parser.add_argument(
        "--dest-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        metavar="DIR",
        help=f"Local folder for the copies (default: {DEFAULT_DATA_DIR})",
    )
    parser.add_argument(
        "--use-backup",
        type=str,
        default=None,
        metavar="DATE",
        help="Copy the nightly backup of this date (YYYY-MM-DD) instead of the live file "
        "(default: copy the live file, and use the latest backup if the copy fails its check)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace copies that already exist, even if the NAS file is not newer "
        "(default: replace a copy only if the NAS file was modified later, otherwise keep it and check it)",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        choices=LOG_LEVELS,
        default="INFO",
        metavar="LEVEL",
        help="Logging level: DEBUG, INFO, WARNING, ERROR, CRITICAL (default: INFO)",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=Path("logs") / f"{Path(__file__).stem}.log",
        metavar="FILE",
        help="Path to log file (default: logs/01_copy_databases.log)",
    )
    return parser.parse_args()

################################################################################
### Copy and check functions
################################################################################

def copy_file(source: Path, dest: Path) -> None:
    """Copy a file in large chunks, with a progress bar in bytes.

    The copy goes to a temporary name first, so a stopped run never leaves a
    partial file under the final name.

    Args:
        source: The file to read
        dest: The final path of the copy
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    temporary = dest.with_name(dest.name + ".part")
    total = source.stat().st_size
    with source.open("rb") as reader, temporary.open("wb") as writer:
        with tqdm(total=total, unit="B", unit_scale=True, desc=f"Copying {source.name}") as bar:
            while chunk := reader.read(CHUNK_BYTES):
                writer.write(chunk)
                bar.update(len(chunk))
    # Give the copy the modification time of the source, so a later run can
    # tell which version of the source the copy came from.
    source_stat = source.stat()
    os.utime(temporary, ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns))
    temporary.replace(dest)


def is_newer(source: Path, dest: Path) -> bool:
    """Tell whether the source file was modified later than the local copy.

    Args:
        source: The file on the NAS
        dest: The local copy

    Returns:
        True if the source modification time is later than that of the copy
    """
    return source.stat().st_mtime_ns > dest.stat().st_mtime_ns


def check_database(path: Path) -> bool:
    """Check that a database copy is complete and readable.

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
            for name in tqdm(tables, desc=f"Checking {path.name}"):
                # Reading every row, with the table's own B-tree, fails on a damaged page.
                connection.execute(f"SELECT COUNT(*) FROM (SELECT * FROM {quote_identifier(name)})").fetchone()
        finally:
            connection.close()
    except sqlite3.DatabaseError as e:
        logger.warning(f"Check failed for {path.name}: {e}")
        return False
    return True


def find_latest_backup(source_dir: Path, file_name: str) -> Optional[str]:
    """Find the date of the latest nightly backup of a database.

    Backups are named <file_name>-YYYY-MM-DD.

    Args:
        source_dir: Folder that holds the databases
        file_name: Name of the live database file

    Returns:
        The latest date as YYYY-MM-DD, or None if there is no backup
    """
    dates = [p.name[len(file_name) + 1:] for p in source_dir.glob(f"{file_name}-????-??-??")]
    return max(dates) if dates else None


def copy_database(label: str, args: argparse.Namespace) -> Path:
    """Copy one database and check the copy.

    Args:
        label: "library" or "blobs"
        args: Parsed arguments

    Returns:
        Path of the checked copy

    Raises:
        FileNotFoundError: If the source file does not exist
        ValueError: If no copy passes the check
    """
    file_name = DATABASE_FILES[label]
    dest = args.dest_dir / file_name

    # Plan the copies to try, in order: the live file and then the latest
    # backup, or only the backup the user named.
    attempts: list[tuple[str, Path]] = []
    if args.use_backup:
        attempts.append((f"backup {args.use_backup}", args.source_dir / f"{file_name}-{args.use_backup}"))
    else:
        attempts.append(("live file", args.source_dir / file_name))
        latest = find_latest_backup(args.source_dir, file_name)
        if latest:
            attempts.append((f"backup {latest}", args.source_dir / f"{file_name}-{latest}"))

    for description, source in attempts:
        if not source.exists():
            raise FileNotFoundError(f"Source file not found: {source}")
        if dest.exists() and not args.overwrite and not is_newer(source, dest):
            logger.info(f"Keeping existing copy {dest} (the NAS file is not newer; use --overwrite to replace it)")
        else:
            if dest.exists() and not args.overwrite:
                logger.info(f"Replacing {dest}: the NAS file is newer")
            logger.info(f"Copying {description}: {source} -> {dest}")
            copy_file(source, dest)
            if dest.stat().st_size != source.stat().st_size:
                # The live file can grow while it is copied, so this is a warning.
                logger.warning(
                    f"Size differs: source {source.stat().st_size} bytes, copy {dest.stat().st_size} bytes"
                )
        if check_database(dest):
            logger.info(f"Check passed for {dest} ({description}, {dest.stat().st_size:,} bytes)")
            return dest
        logger.warning(f"Check failed for the copy of the {description}")
        dest.unlink(missing_ok=True)
        # A kept copy that fails the check must be replaced on the next attempt.
        args.overwrite = True

    raise ValueError(f"No copy of {file_name} passed the check")

################################################################################
### Main function
################################################################################

def main() -> None:
    """Run the script: parse arguments, set up logging, and copy the databases."""
    args = parse_arguments()
    setup_logging(args.log_level, args.log_file)

    try:
        if not args.source_dir.is_dir():
            logger.error(f"Source folder not found: {args.source_dir}")
            sys.exit(3)
        logger.info("Copy started")
        for label in DATABASE_FILES:
            copy_database(label, args)
        logger.info("Copy completed successfully")
    except FileNotFoundError as e:
        logger.error(f"File not found: {e}")
        sys.exit(3)
    except PermissionError as e:
        logger.error(f"Permission denied: {e}")
        sys.exit(3)
    except OSError as e:
        logger.error(f"File read or write error: {e}")
        sys.exit(3)
    except (ValueError, TypeError) as e:
        logger.error(f"Invalid data: {e}")
        sys.exit(4)
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
