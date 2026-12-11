#!/usr/bin/env python
################################################################################
### 03_export_tables.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Export every table of the local Plex database copies as a CSV file.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import argparse
import csv
import logging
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
    LOG_LEVELS,
    blob_kind,
    find_fts_tables,
    format_csv_value,
    list_tables,
    open_database,
    quote_identifier,
    setup_logging,
)

################################################################################
### Constants
################################################################################

DEFAULT_OUTPUT_DIR = Path("results") / "03_tables"
BATCH_ROWS = 5000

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
            "Export every table of the local Plex database copies as a CSV file, "
            "one folder per database. A BLOB value is written as its size and its "
            "first 32 bytes in hex, and the column <name>_kind names the kind of "
            "data (png, jpeg, and so on)."
        ),
        epilog="For more information, see README.md",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        metavar="DIR",
        help=f"Folder with the local database copies (default: {DEFAULT_DATA_DIR})",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        metavar="DIR",
        help=f"Output folder (default: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--tables",
        type=str,
        nargs="+",
        default=None,
        metavar="NAME",
        help="Export only these tables (default: all tables)",
    )
    parser.add_argument(
        "--max-rows",
        type=int,
        default=None,
        metavar="N",
        help="Export at most N rows per table (default: all rows)",
    )
    parser.add_argument(
        "--include-fts",
        action="store_true",
        help="Also export the full-text search tables and their shadow tables (default: skip them)",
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
        help="Path to log file (default: logs/03_export_tables.log)",
    )
    return parser.parse_args()

################################################################################
### Export functions
################################################################################

def find_blob_columns(connection: sqlite3.Connection, table: str, column_info: list[tuple]) -> list[str]:
    """Find the columns of a table that hold BLOB values.

    A column is a candidate if its declared type says BLOB or is empty (SQLite
    then keeps any value). One scan of the table tests all candidates.

    Args:
        connection: An open connection
        table: The table name
        column_info: Rows of PRAGMA table_info for the table

    Returns:
        Names of the columns that hold at least one BLOB value
    """
    candidates = [c[1] for c in column_info if not (c[2] or "") or "BLOB" in (c[2] or "").upper()]
    if not candidates:
        return []
    tests = ", ".join(f"MAX(typeof({quote_identifier(c)}) = 'blob')" for c in candidates)
    flags = connection.execute(f"SELECT {tests} FROM {quote_identifier(table)}").fetchone()
    return [c for c, flag in zip(candidates, flags) if flag]


def export_table(connection: sqlite3.Connection, table: str, path: Path, max_rows: Optional[int]) -> int:
    """Write one table to a CSV file.

    Args:
        connection: An open connection
        table: The table name
        path: Output CSV file
        max_rows: Maximum number of rows, or None for all

    Returns:
        The number of rows written
    """
    column_info = connection.execute(f"PRAGMA table_info({quote_identifier(table)})").fetchall()
    names = [c[1] for c in column_info]
    if not names:
        raise sqlite3.OperationalError(f"table {table} has no readable columns")
    blob_columns = find_blob_columns(connection, table, column_info)
    blob_positions = [names.index(c) for c in blob_columns]

    # The header has one extra <name>_kind column after each name, for BLOB columns only.
    header = list(names) + [f"{c}_kind" for c in blob_columns]
    query = f"SELECT * FROM {quote_identifier(table)}"
    if max_rows is not None:
        query += f" LIMIT {int(max_rows)}"

    path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    cursor = connection.execute(query)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        while batch := cursor.fetchmany(BATCH_ROWS):
            for row in batch:
                # The kind is read from the raw bytes, before the value becomes text.
                kinds = [blob_kind(row[i]) if isinstance(row[i], bytes) else "" for i in blob_positions]
                writer.writerow([format_csv_value(v) for v in row] + kinds)
            written += len(batch)
    return written

################################################################################
### Main function
################################################################################

def main() -> None:
    """Run the script: parse arguments, set up logging, and export the tables."""
    args = parse_arguments()
    setup_logging(args.log_level, args.log_file)

    try:
        paths = {label: args.data_dir / name for label, name in DATABASE_FILES.items()}
        for path in paths.values():
            if not path.exists():
                logger.error(f"Database copy not found: {path} (run 01_copy_databases.py first)")
                sys.exit(3)
        logger.info("Table export started")
        failed: list[str] = []
        for label, path in paths.items():
            connection = open_database(path)
            try:
                tables = list_tables(connection)
                virtual, shadow = find_fts_tables(tables)
                names = [t["name"] for t in tables]
                if args.tables:
                    names = [n for n in names if n in args.tables]
                if not args.include_fts:
                    skipped = [n for n in names if n in virtual or n in shadow]
                    names = [n for n in names if n not in virtual and n not in shadow]
                    logger.info(f"{label}: skipping {len(skipped)} full-text search tables (use --include-fts)")
                for name in tqdm(names, desc=f"Exporting {label}"):
                    try:
                        rows = export_table(connection, name, args.output_dir / label / f"{name}.csv", args.max_rows)
                        logger.info(f"{label}.{name}: {rows} rows")
                    except sqlite3.Error as e:
                        # One unreadable table must not stop the others.
                        logger.warning(f"{label}.{name}: skipped ({e})")
                        failed.append(f"{label}.{name}")
            finally:
                connection.close()
        if failed:
            logger.warning(f"{len(failed)} tables were skipped: {', '.join(failed)}")
        logger.info("Table export completed successfully")
    except FileNotFoundError as e:
        logger.error(f"File not found: {e}")
        sys.exit(3)
    except PermissionError as e:
        logger.error(f"Permission denied: {e}")
        sys.exit(3)
    except (ValueError, TypeError) as e:
        logger.error(f"Invalid data: {e}")
        sys.exit(4)
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
