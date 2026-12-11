#!/usr/bin/env python
################################################################################
### 04_run_query.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Run a SQL file against a local Plex database copy, and write the result as a
### CSV file. Uses the same read-only connection as the other scripts, so
### queries work on tables whose indexes use the Plex collation icu_root.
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

# Local imports
from plex_tagger_helper import (
    DATABASE_FILES,
    DEFAULT_DATA_DIR,
    LOG_LEVELS,
    format_csv_value,
    open_database,
    setup_logging,
)

################################################################################
### Constants
################################################################################

DEFAULT_OUTPUT_DIR = Path("results") / "04_queries"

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
            "Run one SQL file (one statement) against a local Plex database copy. "
            "The result goes to <output-dir>/<sql file name>.csv, and the first rows "
            "are shown in the terminal."
        ),
        epilog="For more information, see README.md",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    required = parser.add_argument_group("required arguments")
    required.add_argument(
        "--sql-file",
        type=Path,
        required=True,
        metavar="FILE",
        help="SQL file with one statement (for example src/sql/01_library_sections.sql)",
    )
    parser.add_argument(
        "--database",
        type=str,
        choices=list(DATABASE_FILES),
        default="library",
        metavar="NAME",
        help="Which database to query: library or blobs (default: library)",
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
        "--show-rows",
        type=int,
        default=25,
        metavar="N",
        help="Number of rows to print in the terminal (default: 25)",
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
        help="Path to log file (default: logs/04_run_query.log)",
    )
    return parser.parse_args()

################################################################################
### Main function
################################################################################

def main() -> None:
    """Run the script: parse arguments, set up logging, and run the query."""
    args = parse_arguments()
    setup_logging(args.log_level, args.log_file)

    try:
        database = args.data_dir / DATABASE_FILES[args.database]
        for path in (args.sql_file, database):
            if not path.exists():
                logger.error(f"File not found: {path}")
                sys.exit(3)
        sql = args.sql_file.read_text()
        connection = open_database(database)
        try:
            cursor = connection.execute(sql)
            header = [d[0] for d in cursor.description]
            rows = cursor.fetchall()
        finally:
            connection.close()

        out = args.output_dir / f"{args.sql_file.stem}.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows([[format_csv_value(v) for v in row] for row in rows])
        logger.info(f"{args.sql_file.name}: {len(rows)} rows written to {out}")

        # Show the first rows, with long values cut short.
        print("\t".join(header))
        for row in rows[: args.show_rows]:
            print("\t".join(str(format_csv_value(v))[:60] for v in row))
        if len(rows) > args.show_rows:
            print(f"... {len(rows) - args.show_rows} more rows in {out}")
    except sqlite3.OperationalError as e:
        logger.error(f"Invalid SQL: {e}")
        sys.exit(4)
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
