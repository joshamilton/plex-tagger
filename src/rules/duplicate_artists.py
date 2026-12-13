################################################################################
### rules/duplicate_artists.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The rule that each artist has one row per library. Not implemented yet: the
### module only proves the path of a run (copy, read, report, exit codes).
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import argparse
import logging

# Local imports
from plex_changes import Change, RunContext

################################################################################
### Constants
################################################################################

NAME = "duplicate-artists"
HELP = "Each artist has one row per library (not implemented)."
METHOD = "api"

logger = logging.getLogger(__name__)

################################################################################
### Rule functions
################################################################################

def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the options of the rule. This rule has none.

    Args:
        parser: The parser of plex_tagger.py
    """


def find_changes(context: RunContext) -> list[Change]:
    """Find the changes that the rule needs. This rule does not read the database.

    Args:
        context: The context of the run

    Returns:
        An empty list
    """
    logger.warning(f"{NAME}: the rule is not implemented; no changes found")
    return []


def apply_change(change: Change, context: RunContext) -> None:
    """Make one change through the API. This rule has no change to make.

    Args:
        change: The change to make
        context: The context of the run

    Raises:
        NotImplementedError: Always
    """
    raise NotImplementedError(f"{NAME}: apply is not implemented")
