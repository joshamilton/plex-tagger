#!/usr/bin/env python
################################################################################
### plex_tagger.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Make the metadata of one Plex music library match the tags of the files.
### Each run works on the library folder given with --dir. It copies the newest
### databases and works out the changes (rebuild_library.py). Unless --dry-run is
### given, it puts the copies into the test server, rebuilds the library there
### through the Plex API and SQL on the stopped server, stops the server, and
### writes the finished databases. The report, the log, and the finished
### databases go to the library folder. It never touches the production server.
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
import rebuild_library
from plex_api import PlexServerError, add_token_filter
from plex_changes import REPORT_FILE_NAME, RunContext, write_report
from plex_tagger_helper import (
    CATALOG_FILE_NAME,
    DATABASE_FILES,
    DEFAULT_CATALOG_DIR,
    DEFAULT_DATA_DIR,
    DEFAULT_PLEX_BLOBS_DB,
    DEFAULT_PLEX_LIBRARY_DB,
    LOG_LEVELS,
    check_step_count,
    setup_logging,
    start_steps,
)
from scratch_server import DEFAULT_TEST_SERVER_DIR, ScratchServer, remove_finished_databases

################################################################################
### Constants
################################################################################

LOG_FILE_NAME = f"{Path(__file__).stem}.log"

logger = logging.getLogger(__name__)

################################################################################
### Command-line arguments
################################################################################

def non_negative_integer(text: str) -> int:
    """Read a whole number of 0 or more, for an option.

    Args:
        text: The text of the option

    Returns:
        The number

    Raises:
        argparse.ArgumentTypeError: If the text is not a whole number of 0 or more
    """
    try:
        number = int(text)
    except ValueError:
        number = -1
    if number < 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of 0 or more")
    return number


def positive_integer(text: str) -> int:
    """Read a whole number of 1 or more, for an option.

    Args:
        text: The text of the option

    Returns:
        The number

    Raises:
        argparse.ArgumentTypeError: If the text is not a whole number of 1 or more
    """
    try:
        number = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if number < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not 1 or more")
    return number


def parse_arguments() -> argparse.Namespace:
    """Parse command-line arguments.

    argparse exits with status 2 when the arguments are invalid.

    Returns:
        Parsed arguments namespace.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Make the metadata of one Plex music library match the tags of the files. "
            "Each run works on one library folder (--dir). It copies the newest databases and the catalog "
            "of the folder. It puts the copies into the test server, "
            "empties and scans the music library there, writes the tags of the catalog and empties every "
            "other tag through the Plex API, deletes the play state of the music and the rows without an item "
            "and separates album rows with SQL on the stopped server, stops it, and writes the finished "
            "databases. With --dry-run no server is started. The changes are written to a report. "
            "The report, the log, and the finished databases go to the library folder."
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
        ("--plex-library-db", DEFAULT_PLEX_LIBRARY_DB, "Plex library database to copy"),
        ("--plex-blobs-db", DEFAULT_PLEX_BLOBS_DB, "Plex blobs database to copy"),
    ):
        sources.add_argument(
            option, type=Path, default=default, metavar="FILE", help=f"{description} (default: {default})"
        )
    sources.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        metavar="DIR",
        help=f"Folder for the working copies of the Plex databases (default: {DEFAULT_DATA_DIR})",
    )
    sources.add_argument(
        "--catalog-dir",
        type=Path,
        default=DEFAULT_CATALOG_DIR,
        metavar="DIR",
        help=f"Folder for the working copy of the catalog database (default: {DEFAULT_CATALOG_DIR})",
    )

    server = parser.add_argument_group("Scratch Plex server (not used with --dry-run)")
    server.add_argument(
        "--test-server-dir",
        type=Path,
        default=DEFAULT_TEST_SERVER_DIR,
        metavar="DIR",
        help="Folder of the test server on the mounted share, the folder that holds config/ "
        f"(default: {DEFAULT_TEST_SERVER_DIR})",
    )

    tests = parser.add_argument_group("Test on real files (test server only)")
    tests.add_argument(
        "--test-set",
        type=Path,
        default=None,
        metavar="FILE",
        help="YAML file of a set of folders (name, library, folders). The run works on a test library "
        "that is made from these folders on the test server, and the library is deleted at the end. "
        "No finished databases are written, unless --keep-test-library is given "
        "(default: the run works on the real library)",
    )
    tests.add_argument(
        "--keep-test-library",
        action="store_true",
        help="Leave the test library on the test server, to look at it in the web app, and write the finished "
        "databases, which then hold the test library. Never copy them to production. "
        "The next run loads fresh copies of the databases and discards it",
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
        "--poll-seconds",
        type=positive_integer,
        default=30,
        metavar="N",
        help="Seconds between two reads of the library while Plex works (default: 30). Use a large value, "
        "for example 600, on a long production run",
    )
    parser.add_argument(
        "--scan-rounds",
        type=non_negative_integer,
        default=3,
        metavar="N",
        help="How many times the run may scan again the folders that lack tracks, one folder at a time, when the "
        "first scan of the library finds fewer tracks than the catalog holds (default: 3). 0: stop at once when "
        "the scan is short. A run never goes on with a missing track",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Copy the newest databases, read them, and write the report; start no server and change "
        "nothing (default: apply the changes on the test server)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Folder for the report and the finished databases, with no subfolder (default: the folder of --dir)",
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

    folders = parser.add_argument_group("Folders that the scan skips")
    folders.add_argument(
        "--extra-folders-file",
        type=Path,
        default=rebuild_library.DEFAULT_EXTRA_FOLDERS_FILE,
        metavar="FILE",
        help="YAML file with the folders that the scan skips because their names start with a dot. Each is "
        f"added as a further folder of its library (default: {rebuild_library.DEFAULT_EXTRA_FOLDERS_FILE})",
    )
    args = parser.parse_args()
    # These defaults follow --dir, so they are known only after the parse.
    if args.output_dir is None:
        args.output_dir = args.dir
    if args.log_file is None:
        args.log_file = args.dir / LOG_FILE_NAME
    return args

################################################################################
### Run functions
################################################################################

def run_rebuild(context: RunContext, report_path: Path) -> bool:
    """Work out the changes, apply them unless this is a dry run, and write the report.

    apply_changes updates the rows of the list that find_changes made and adds rows of its
    own to it. The report is written even when a step fails or an error stops the run.

    Args:
        context: The context of the run
        report_path: The CSV file for the report

    Returns:
        True if no step failed (or it was a dry run)
    """
    try:
        changes = rebuild_library.find_changes(context)
        context.report = changes
        logger.info(f"{len(changes)} row(s) of the report are planned")
        if context.args.dry_run:
            return True
        return rebuild_library.apply_changes(context, changes)
    finally:
        write_report(context.report, report_path)

def explain_server_error(scratch: ScratchServer) -> None:
    """Write to the log, as errors, what Plex says about an error of its database, and which index and row are damaged.

    The lines of SQLite in the log of Plex come first, then the check of the library database with the SQLite of Plex
    (several minutes). Nothing here may hide the error that stopped the run, so a failure of the check is only logged.

    Args:
        scratch: The test server, which must be running
    """
    try:
        for line in scratch.sqlite_error_lines():
            logger.error(f"Plex log: {line}")
        logger.error("Checking the library database for a damaged index (this takes several minutes)")
        for line in scratch.check_library_database():
            logger.error(f"Plex SQLite check: {line}")
    except Exception as e:
        logger.error(f"The check of the library database could not run: {e}")


def run_on_scratch_server(context: RunContext, scratch: ScratchServer, report_path: Path, finished_dir: Path) -> bool:
    """Run the rebuild on the test server, and write the finished databases.

    The steps: stop the server, put the working copies into it, start it, rebuild the
    library, stop it cleanly, copy its databases to the finished folder, and check the
    finished databases. After a failed step or an error the server is stopped and no
    finished databases are written. A run on a test library (--test-set) writes them only
    with --keep-test-library.

    Args:
        context: The context of the run
        scratch: The test server
        report_path: The CSV file for the report
        finished_dir: The folder for the finished databases (the library folder)

    Returns:
        True if no step failed and the finished databases are written
    """
    remove_finished_databases(finished_dir)
    # The databases of the server are replaced next, so files that a killed server left do not matter.
    scratch.stop(require_clean=False)
    try:
        scratch.load_databases({label: context.paths[label] for label in DATABASE_FILES})
        scratch.start_and_wait()
        context.client = scratch.client
        context.scratch = scratch
        # The scan step checks these before it scans a library again.
        context.state["machine_identifier"] = scratch.settings.machine_identifier
        context.state["server_started_at"] = scratch.started_at()
        succeeded = run_rebuild(context, report_path)
    except BaseException as error:
        # A 500 of Plex can come from a damaged index of the database. Say which index and which row, while the server runs.
        if isinstance(error, PlexServerError) and error.status_code == 500:
            explain_server_error(scratch)
        # Leave no server running on a half-finished run. Keep the first error.
        try:
            scratch.stop(require_clean=False)
        except Exception as e:
            logger.error(f"The test server could not be stopped: {e}")
        raise
    scratch.stop()
    if succeeded and (context.args.test_set is None or context.args.keep_test_library):
        scratch.write_finished_databases(finished_dir)
        changes = rebuild_library.check_finished(context, finished_dir)
        if any(change.status == "failed" for change in changes):
            logger.error("The finished databases failed a check")
            succeeded = False
        write_report(context.report, report_path)
    return succeeded

################################################################################
### Main function
################################################################################

def main() -> None:
    """Run the utility: parse arguments, copy the databases, rebuild the library, write the report."""
    args = parse_arguments()
    setup_logging(args.log_level, args.log_file)
    context = None
    try:
        logger.info(f"Run started ({'dry run' if args.dry_run else 'changes are applied on the test server'})")
        scratch = None
        if not args.dry_run:
            # Read the settings first, so that a missing folder stops the run before any copy.
            scratch = ScratchServer(args.test_server_dir, lock_fields=args.locks == "on")
            # The token is known only now. The log never holds it.
            add_token_filter(scratch.token)
        # Every bar is one numbered step of N. N is known before the run starts.
        start_steps(rebuild_library.count_steps(args))
        context = RunContext.from_arguments(args)
        report_path = args.output_dir / REPORT_FILE_NAME
        if scratch is None:
            succeeded = run_rebuild(context, report_path)
        else:
            succeeded = run_on_scratch_server(context, scratch, report_path, args.output_dir)
        if not succeeded:
            sys.exit(1)
        # A run that fails stops early, so only a finished run must show every step.
        check_step_count()
        logger.info("Run completed successfully")
    except FileNotFoundError as e:
        logger.error(f"File not found: {e}")
        sys.exit(3)
    except PermissionError as e:
        logger.error(f"Permission denied: {e}")
        sys.exit(3)
    except OSError as e:
        logger.error(f"File read or write error: {e}")
        sys.exit(3)
    except PlexServerError as e:
        logger.error(f"Plex server: {e}")
        sys.exit(1)
    except (ValueError, TypeError) as e:
        logger.error(f"Invalid data: {e}")
        sys.exit(4)
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        sys.exit(1)
    finally:
        if context is not None:
            context.close()

if __name__ == "__main__":
    main()
