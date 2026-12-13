#!/usr/bin/env python
################################################################################
### plex_tagger.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Make the metadata of the Plex music libraries match the tags of the files.
### Each run copies the newest databases and goes through all the rules in
### rules/__init__.py. Unless --dry-run is given, it puts the copies into the
### scratch server (the test server), applies the changes through the Plex API,
### stops the server, and writes the finished databases. The changes are written
### to a report. It never touches the production server.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import argparse
import logging
import sys
from pathlib import Path
from types import ModuleType

# Third-party imports
from tqdm import tqdm

# Local imports
from plex_api import PlexServerError, add_token_filter, redact_token
from plex_changes import REPORT_FILE_NAME, Change, RunContext, write_report
from plex_tagger_helper import (
    DATABASE_FILES,
    DEFAULT_CATALOG_DIR,
    DEFAULT_DATA_DIR,
    DEFAULT_LOSSLESS_CATALOG,
    DEFAULT_LOSSY_CATALOG,
    DEFAULT_PLEX_BLOBS_DB,
    DEFAULT_PLEX_LIBRARY_DB,
    LOG_LEVELS,
    setup_logging,
)
from rules import RULES
from scratch_server import DEFAULT_TEST_SERVER_DIR, ScratchServer, remove_finished_databases

################################################################################
### Constants
################################################################################

DEFAULT_OUTPUT_DIR = Path("results") / "plex_tagger"
FINISHED_FOLDER_NAME = "finished"

logger = logging.getLogger(__name__)

################################################################################
### Command-line arguments
################################################################################

def parse_arguments() -> argparse.Namespace:
    """Parse command-line arguments.

    The rules may add options of their own. argparse exits with status 2 when
    the arguments are invalid.

    Returns:
        Parsed arguments namespace.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Make the metadata of the Plex music libraries match the tags of the files. "
            "Each run copies the newest databases and goes through all the rules in order. "
            "It puts the copies into the scratch server (the test server), applies the changes "
            "through the Plex API, stops the server, and writes the finished databases. "
            "With --dry-run no server is started. The changes are written to a report. The rules are: "
            + "; ".join(f"{module.NAME} ({module.HELP})" for module in RULES)
        ),
        epilog="For more information, see README.md",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    sources = parser.add_argument_group("databases")
    for option, default, description in (
        ("--plex-library-db", DEFAULT_PLEX_LIBRARY_DB, "Plex library database to copy"),
        ("--plex-blobs-db", DEFAULT_PLEX_BLOBS_DB, "Plex blobs database to copy"),
        ("--lossless-catalog", DEFAULT_LOSSLESS_CATALOG, "Lossless catalog database to copy"),
        ("--lossy-catalog", DEFAULT_LOSSY_CATALOG, "Lossy catalog database to copy"),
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
        help=f"Folder for the working copies of the catalog databases (default: {DEFAULT_CATALOG_DIR})",
    )
    sources.add_argument(
        "--library",
        type=str,
        choices=["lossless", "lossy", "both"],
        default="both",
        metavar="LIBRARY",
        help="Libraries the rules work on: lossless, lossy, or both (default: both)",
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

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Copy the newest databases, read them, and write the report; start no server and change "
        "nothing (default: apply the changes on the scratch server)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        metavar="DIR",
        help=f"Folder for the report, and for the finished databases in its folder {FINISHED_FOLDER_NAME} "
        f"(default: {DEFAULT_OUTPUT_DIR})",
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
        help="Path to log file (default: logs/plex_tagger.log)",
    )

    # Each rule adds its own options. Their names begin with the topic of the rule.
    for module in RULES:
        module.add_arguments(parser)
    return parser.parse_args()

################################################################################
### Check before the run
################################################################################

def check_rule_methods(rules: list[ModuleType], dry_run: bool) -> None:
    """Stop with exit 1 when a run that applies changes holds a rule that needs SQL.

    Args:
        rules: The rule modules
        dry_run: True when nothing is applied
    """
    if dry_run:
        return
    for module in rules:
        if module.METHOD != "api":
            logger.error(
                f"{module.NAME}: the method is {module.METHOD}. SQL changes are not supported yet, "
                "so this rule cannot run without --dry-run"
            )
            sys.exit(1)

################################################################################
### Run functions
################################################################################

def run_changes(module: ModuleType, changes: list[Change], context: RunContext) -> bool:
    """Apply the changes of one rule, in order, and stop at the first failure.

    The status of each change is set. The changes after a failed one stay planned.

    Args:
        module: The rule module
        changes: The changes found by the rule
        context: The context of the run

    Returns:
        True if every change was applied
    """
    token = context.client.token if context.client is not None else None
    for change in tqdm(changes, desc=f"Applying {module.NAME}", disable=not changes):
        try:
            module.apply_change(change, context)
        except Exception as e:
            # Any error stops the run. The monthly script reads the exit code.
            change.status = "failed"
            change.message = redact_token(str(e) or type(e).__name__, token)
            logger.error(f"{module.NAME}: change failed at {change.where} ({change.field}): {change.message}")
            return False
        change.status = "applied"
        logger.info(f"{module.NAME}: applied {change.field} at {change.where} ({change.count} item(s))")
    return True


def run_rules(context: RunContext, rules: list[ModuleType], report_path: Path) -> bool:
    """Go through all the rules in order, and write the report.

    The report is written even when a change fails or an error stops the run.

    Args:
        context: The context of the run
        rules: The rule modules, in order
        report_path: The CSV file for the report

    Returns:
        True if every change was applied (or it was a dry run)
    """
    report: list[Change] = []
    try:
        for module in rules:
            changes = module.find_changes(context)
            report.extend(changes)
            logger.info(f"{module.NAME}: {len(changes)} change(s), method {module.METHOD}")
            if context.args.dry_run:
                continue
            if not run_changes(module, changes, context):
                logger.error(f"{module.NAME}: stopped at the first failed change; later rules did not run")
                return False
        return True
    finally:
        write_report(report, report_path)

def run_on_scratch_server(
    context: RunContext, scratch: ScratchServer, rules: list[ModuleType], report_path: Path, finished_dir: Path
) -> bool:
    """Run the rules on the scratch server, and write the finished databases.

    The steps: stop the server, put the working copies into it, start it, apply
    the changes of the rules, stop it cleanly, and copy its databases to the
    finished folder. After a failed change or an error the server is stopped and
    no finished databases are written.

    Args:
        context: The context of the run
        scratch: The scratch server
        rules: The rule modules, in order
        report_path: The CSV file for the report
        finished_dir: The folder for the finished databases

    Returns:
        True if every change was applied and the finished databases are written
    """
    remove_finished_databases(finished_dir)
    scratch.stop()
    try:
        scratch.load_databases({label: context.paths[label] for label in DATABASE_FILES})
        scratch.start_and_wait()
        context.client = scratch.client
        succeeded = run_rules(context, rules, report_path)
    except BaseException:
        # Leave no server running on a half-finished run. Keep the first error.
        try:
            scratch.stop()
        except Exception as e:
            logger.error(f"The scratch server could not be stopped: {e}")
        raise
    scratch.stop()
    if succeeded:
        scratch.write_finished_databases(finished_dir)
    return succeeded

################################################################################
### Main function
################################################################################

def main() -> None:
    """Run the utility: parse arguments, copy the databases, run the rules, write the report."""
    args = parse_arguments()
    setup_logging(args.log_level, args.log_file)
    context = None
    try:
        check_rule_methods(RULES, args.dry_run)
        logger.info(f"Run started ({'dry run' if args.dry_run else 'changes are applied on the scratch server'})")
        scratch = None
        if not args.dry_run:
            # Read the settings first, so that a missing folder stops the run before any copy.
            scratch = ScratchServer(args.test_server_dir)
            # The token is known only now. The log never holds it.
            add_token_filter(scratch.token)
        context = RunContext.from_arguments(args)
        report_path = args.output_dir / REPORT_FILE_NAME
        if scratch is None:
            succeeded = run_rules(context, RULES, report_path)
        else:
            succeeded = run_on_scratch_server(
                context, scratch, RULES, report_path, args.output_dir / FINISHED_FOLDER_NAME
            )
        if not succeeded:
            sys.exit(1)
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
