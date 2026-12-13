################################################################################
### rules/__init__.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The registry of the rules. plex_tagger.py goes through the rules in this
### order. To add a rule, add its module to this folder and one line to RULES.
################################################################################

from . import duplicate_artists

RULES = [
    duplicate_artists,
]
