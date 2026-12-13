#!/usr/bin/env python
################################################################################
### 01_copy_databases.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Copy the Plex library and blobs databases from the NAS to a local folder,
### always the latest files, and check each copy.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import argparse
import logging
import sys
from pathlib import Path

# Local imports
from plex_tagger_helper import (
    DATABASE_FILES,
    DEFAULT_DATA_DIR,
    DEFAULT_SOURCE_DIR,
    LOG_LEVELS,
    check_database,
    copy_and_check,
    setup_logging,
)

################################################################################
### Constants
################################################################################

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
            "always the latest files, then check each copy. A copy that fails its check "
            "is deleted and the script stops. Only the .db files are copied, not the -wal "
            "and -shm files, so changes Plex has not yet merged into the .db file are "
            "missing. The NAS files are only read."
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
### Copy function
################################################################################

def copy_database(label: str, args: argparse.Namespace) -> Path:
    """Copy one database from the source folder and check the copy.

    Args:
        label: "library" or "blobs"
        args: Parsed arguments

    Returns:
        Path of the checked copy

    Raises:
        FileNotFoundError: If the source file does not exist
        ValueError: If the copy fails its check
    """
    file_name = DATABASE_FILES[label]
    dest = args.dest_dir / file_name
    copy_and_check(args.source_dir / file_name, dest, check_database)
    return dest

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
