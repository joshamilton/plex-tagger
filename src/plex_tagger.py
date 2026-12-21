#!/usr/bin/env python
################################################################################
### plex_tagger.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Make the metadata of one Plex music library match the tags of the files.
### Each run works on the library folder given with --dir. It loads the newest
### databases into the stopped test server, scans only the tracks that Plex
### lacks, repairs the library from the catalog with the SQLite of Plex, checks
### the result, and writes the finished databases (repair_library.py). With
### --dry-run it plans the repair on copies and changes nothing. The report, the
### log, and the finished databases go to the library folder. It never touches
### the production server.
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
import repair_library
from plex_api import PlexServerError, add_token_filter
from plex_changes import REPORT_FILE_NAME, write_report
from plex_tagger_helper import (
    CATALOG_FILE_NAME,
    DEFAULT_CATALOG_DIR,
    DATABASE_FILES,
    DEFAULT_DATA_DIR,
    DEFAULT_PLEX_BLOBS_DB,
    DEFAULT_PLEX_LIBRARY_DB,
    LOG_LEVELS,
    check_step_count,
    setup_logging,
    start_steps,
)
from scratch_server import DEFAULT_TEST_SERVER_DIR, ScratchServer

################################################################################
### Constants
################################################################################

LOG_FILE_NAME = f"{Path(__file__).stem}.log"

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
            "Make the metadata of one Plex music library match the tags of the files. "
            "Each run works on one library folder (--dir). It loads the newest databases into the stopped test "
            "server, scans only the tracks that Plex lacks, and repairs the music library with the SQLite of Plex: "
            "every field with a tag holds the tag, every other field is empty, there is one artist row per artist "
            "and one album row per album folder, and the play history of the music is deleted. Then it checks the "
            "result (Plex SQLite, the API, the catalog) and writes the finished databases. With --dry-run it plans "
            "the repair on copies and changes nothing. The report, the log, and the finished databases go to the "
            "library folder."
        ),
        epilog="For more information, see README.md",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    sources = parser.add_argument_group("library and databases")
    sources.add_argument(
        "--dir",
        type=Path,
        required=True,
        metavar="DIR",
        help=f"Folder of the library, for example /music/Lossless. It holds the catalog ({CATALOG_FILE_NAME}), and "
        "it is the default folder of the report, the finished databases, and the log (required)",
    )
    sources.add_argument(
        "--library",
        type=str,
        required=True,
        choices=["lossless", "lossy"],
        metavar="LIBRARY",
        help="Library to work on: lossless or lossy (required)",
    )
    for option, default, description in (
        ("--plex-library-db", DEFAULT_PLEX_LIBRARY_DB, "Plex library database to copy (it is only read)"),
        ("--plex-blobs-db", DEFAULT_PLEX_BLOBS_DB, "Plex blobs database to copy (it is only read)"),
    ):
        sources.add_argument(
            option, type=Path, default=default, metavar="FILE", help=f"{description} (default: {default})"
        )
    sources.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        metavar="DIR",
        help=f"Folder for the copies of the Plex databases of a dry run (default: {DEFAULT_DATA_DIR})",
    )
    sources.add_argument(
        "--catalog-dir",
        type=Path,
        default=DEFAULT_CATALOG_DIR,
        metavar="DIR",
        help=f"Folder for the working copy of the catalog database (default: {DEFAULT_CATALOG_DIR})",
    )
    sources.add_argument(
        "--extra-folders-file",
        type=Path,
        default=repair_library.DEFAULT_EXTRA_FOLDERS_FILE,
        metavar="FILE",
        help="YAML file with the folders that the scan of Plex skips because their names start with a dot. Each "
        "is added as a further folder of its library when the library lacks it "
        f"(default: {repair_library.DEFAULT_EXTRA_FOLDERS_FILE})",
    )

    server = parser.add_argument_group("test server (not used with --dry-run)")
    server.add_argument(
        "--test-server-dir",
        type=Path,
        default=DEFAULT_TEST_SERVER_DIR,
        metavar="DIR",
        help="Folder of the test server, the folder that holds config/. The plan of the repair is written to its "
        f"subfolder {repair_library.WORK_FOLDER_NAME}/ (default: {DEFAULT_TEST_SERVER_DIR})",
    )

    parser.add_argument(
        "--locks",
        type=str,
        choices=["on", "off"],
        default="on",
        help="on: lock every field that the utility sets or clears. off: lock no field, and unlock every "
        "field that is locked, whoever locked it (default: on)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Copy the newest databases to --data-dir, plan the repair, and write the report; start no server and "
        "change nothing (default: repair the library on the test server)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Folder for the report and the finished databases, with no subfolder (default: the folder of --dir). "
        "A live run deletes the finished databases there first, so the input databases must be in another folder",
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
        default=None,
        metavar="FILE",
        help=f"Path to log file (default: {LOG_FILE_NAME} in the folder of --dir)",
    )
    args = parser.parse_args()
    # These defaults follow --dir, so they are known only after the parse.
    if args.output_dir is None:
        args.output_dir = args.dir
    if args.log_file is None:
        args.log_file = args.dir / LOG_FILE_NAME
    # A live run deletes the finished databases of --output-dir before it loads its input, so the input must be
    # somewhere else.
    if not args.dry_run:
        finished = {(args.output_dir / name).resolve() for name in DATABASE_FILES.values()}
        for option, path in (("--plex-library-db", args.plex_library_db), ("--plex-blobs-db", args.plex_blobs_db)):
            if path.resolve() in finished:
                parser.error(
                    f"{option} is a finished database of --output-dir, which a live run deletes before it starts. "
                    "Copy the file to another folder, or give another --output-dir"
                )
    return args

################################################################################
### Main function
################################################################################

def main() -> None:
    """Run the utility: parse arguments, repair the library (or plan it), and write the report."""
    args = parse_arguments()
    setup_logging(args.log_level, args.log_file)
    run = None
    scratch = None
    report_path = args.output_dir / REPORT_FILE_NAME
    try:
        logger.info(f"Run started ({'dry run' if args.dry_run else 'the library is repaired on the test server'})")
        if not args.dry_run:
            # Read the settings first, so that a missing folder stops the run before any copy.
            scratch = ScratchServer(args.test_server_dir)
            # The token is known only now. The log never holds it.
            add_token_filter(scratch.token)
        # Every bar is one numbered step of N. N is known before the run starts.
        start_steps(repair_library.count_steps(args.dry_run))
        run = repair_library.make_run(args, scratch)
        if scratch is None:
            repair_library.run_dry(run, args)
        else:
            repair_library.run_live(run, args)
        check_step_count()
        logger.info("Run completed successfully")
    except BaseException as error:
        # Leave no server running after a failed run. Keep the first error.
        if scratch is not None:
            try:
                scratch.stop_container(require_clean=False)
            except Exception as e:
                logger.error(f"The test server could not be stopped: {e}")
        exit_with_error(error)
    finally:
        if run is not None:
            write_report(repair_library.summary_report(run), report_path)


def exit_with_error(error: BaseException) -> None:
    """Log the error that stopped the run and exit with its status (3 files, 1 Plex or other, 4 data)."""
    if isinstance(error, SystemExit):
        raise error
    if isinstance(error, KeyboardInterrupt):
        logger.error("The run was stopped")
        sys.exit(130)
    if isinstance(error, FileNotFoundError):
        logger.error(f"File not found: {error}")
        sys.exit(3)
    if isinstance(error, PermissionError):
        logger.error(f"Permission denied: {error}")
        sys.exit(3)
    if isinstance(error, OSError):
        logger.error(f"File read or write error: {error}")
        sys.exit(3)
    if isinstance(error, PlexServerError):
        logger.error(f"Plex server: {error}")
        sys.exit(1)
    if isinstance(error, (ValueError, TypeError)):
        logger.error(f"Invalid data: {error}")
        sys.exit(4)
    logger.error(f"Unexpected error: {error}", exc_info=error)
    sys.exit(1)


if __name__ == "__main__":
    main()
