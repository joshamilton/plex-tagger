################################################################################
### test_rules.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of the rule registry and of the empty duplicate-artists rule.
################################################################################

import argparse

import pytest

import plex_tagger
from plex_changes import RunContext
from rules import RULES, duplicate_artists

from test_plex_changes import make_arguments, make_change


def test_every_rule_has_the_names_a_rule_needs():
    assert RULES
    for module in RULES:
        assert isinstance(module.NAME, str) and module.NAME
        assert isinstance(module.HELP, str) and module.HELP
        assert module.METHOD in ("api", "sql")
        for function in ("add_arguments", "find_changes", "apply_change"):
            assert callable(getattr(module, function))


def test_the_registry_holds_the_empty_rule_first():
    assert RULES[0] is duplicate_artists
    assert duplicate_artists.NAME == "duplicate-artists"
    assert duplicate_artists.METHOD == "api"


def test_the_empty_rule_adds_no_options():
    parser = argparse.ArgumentParser()
    duplicate_artists.add_arguments(parser)
    assert vars(parser.parse_args([])) == {}


def test_the_empty_rule_finds_no_change(source_tree):
    context = RunContext.from_arguments(make_arguments(source_tree))
    try:
        assert duplicate_artists.find_changes(context) == []
    finally:
        context.close()


def test_the_empty_rule_does_not_apply(source_tree):
    with pytest.raises(NotImplementedError):
        duplicate_artists.apply_change(make_change(), None)


def test_the_registry_runs_every_rule_and_the_report_is_empty(source_tree, tmp_path):
    context = RunContext.from_arguments(make_arguments(source_tree))
    try:
        report = tmp_path / "report.csv"
        assert plex_tagger.run_rules(context, RULES, report) is True
        assert report.read_text().count("\n") == 1
    finally:
        context.close()
