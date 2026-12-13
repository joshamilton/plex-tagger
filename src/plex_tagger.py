#!/usr/bin/env python
################################################################################
### plex_tagger.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Make the metadata of the Plex music libraries match the tags of the files.
### Each run copies the newest databases, goes through all the rules in
### rules/__init__.py, and applies the changes through the Plex API, unless
### --dry-run is given. The changes are written to a report.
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

################################################################################
### Constants
################################################################################

DEFAULT_OUTPUT_DIR = Path("results") / "plex_tagger"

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
            "Each run copies the newest databases, goes through all the rules in order, "
            "and applies the changes through the Plex API. With --dry-run nothing is "
            "changed in Plex. The changes are written to a report. The rules are: "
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

    server = parser.add_argument_group("Scratch Plex server (required unless --dry-run)")
    server.add_argument(
        "--server-url",
        type=str,
        default=None,
        metavar="URL",
        help="Address of the scratch server, for example http://<nas-address>:<test-port> (default: none)",
    )
    server.add_argument(
        "--server-id",
        type=str,
        default=None,
        metavar="ID",
        help="Machine identifier that the scratch server at --server-url must report (default: none)",
    )
    server.add_argument(
        "--plex-token",
        type=str,
        default=None,
        metavar="TOKEN",
        help="Plex token for the scratch server (default: none)",
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Copy the newest databases, read them, and write the report; change nothing in Plex "
        "(default: apply the changes)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        metavar="DIR",
        help=f"Folder for the report (default: {DEFAULT_OUTPUT_DIR})",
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
### Checks before the run
################################################################################

def check_arguments(args: argparse.Namespace) -> None:
    """Stop with exit 2 when a run that applies changes lacks a server option.

    The message names the missing options and never shows the token.

    Args:
        args: The parsed arguments
    """
    if args.dry_run:
        return
    missing = [
        option
        for option, value in (
            ("--server-url", args.server_url),
            ("--server-id", args.server_id),
            ("--plex-token", args.plex_token),
        )
        if not value
    ]
    if missing:
        logger.error(f"A run without --dry-run needs {', '.join(missing)}")
        sys.exit(2)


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
    token = context.args.plex_token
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

################################################################################
### Main function
################################################################################

def main() -> None:
    """Run the utility: parse arguments, copy the databases, run the rules, write the report."""
    args = parse_arguments()
    setup_logging(args.log_level, args.log_file)
    # The log never holds the token, even in an error message or a traceback.
    add_token_filter(args.plex_token)

    context = None
    try:
        check_arguments(args)
        check_rule_methods(RULES, args.dry_run)
        logger.info(f"Run started ({'dry run' if args.dry_run else 'changes are applied'})")
        context = RunContext.from_arguments(args)
        if context.client is not None:
            context.client.check_identity(args.server_id)
        succeeded = run_rules(context, RULES, args.output_dir / REPORT_FILE_NAME)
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
