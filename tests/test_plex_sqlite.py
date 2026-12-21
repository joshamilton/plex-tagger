################################################################################
### test_plex_sqlite.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_sqlite.py: how the throwaway container of Plex SQLite is
### found and started, the script that it runs, and how the output of the check
### is read. No test runs Docker.
################################################################################

import subprocess
from pathlib import Path

import pytest

import plex_sqlite
from plex_api import PlexServerError

################################################################################
### The runner
################################################################################

def fake_inspect(values):
    def inspect(field_format):
        if field_format == "{{.Config.Image}}":
            return values["image"]
        if "Mounts" in field_format:
            return values["config"]
        return values["env"]

    return inspect


TEST_SERVER = {"image": "plexinc/pms-docker:1.43", "config": "/volume1/docker/plex-test/config",
               "env": "PLEX_UID=1026\nPLEX_GID=100\nTZ=UTC"}


def test_the_runner_uses_the_image_the_folder_and_the_user_of_the_test_server(tmp_path):
    runner = plex_sqlite.find_runner(tmp_path, fake_inspect(TEST_SERVER))
    assert runner.image == "plexinc/pms-docker:1.43"
    assert runner.host_dir == "/volume1/docker/plex-test"
    assert runner.user == "1026:100"


@pytest.mark.parametrize("env", ["PLEX_UID=0\nPLEX_GID=0", "TZ=UTC"])
def test_a_test_server_that_runs_as_root_or_names_no_user_is_refused(tmp_path, env):
    with pytest.raises(PlexServerError):
        plex_sqlite.find_runner(tmp_path, fake_inspect({**TEST_SERVER, "env": env}))


def test_a_file_of_the_test_server_has_its_path_below_the_mount_point(tmp_path):
    runner = plex_sqlite.SqliteRunner(tmp_path, "/volume1/docker/plex-test", "image", "1026:100")
    assert runner.container_path(tmp_path / "work" / "plan.db") == "/plex-test/work/plan.db"
    with pytest.raises(ValueError):
        runner.container_path(Path("/elsewhere/plan.db"))


def test_the_container_has_no_network_runs_as_the_plex_user_and_mounts_only_the_test_server(tmp_path, monkeypatch):
    seen = {}

    def fake_run(command, **options):
        seen["command"], seen["input"] = command, options["input"]
        return subprocess.CompletedProcess(command, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(plex_sqlite.subprocess, "run", fake_run)
    runner = plex_sqlite.SqliteRunner(tmp_path, "/volume1/docker/plex-test", "image", "1026:100")
    lines = plex_sqlite.run_statements(runner, tmp_path / "x.db", ["SELECT 1"], read_only=True)
    command = seen["command"]
    assert lines == ["ok"]
    assert command[:4] == ["docker", "--context", "synology", "run"]
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--user") + 1] == "1026:100"
    assert [command[i + 1] for i, part in enumerate(command) if part == "-v"] == ["/volume1/docker/plex-test:/plex-test"]
    assert command[-3:] == ["-bail", "-readonly", "/plex-test/x.db"]
    assert seen["input"] == ".bail on\nBEGIN IMMEDIATE;\nSELECT 1;\nCOMMIT;\n"


def test_in_the_container_on_the_nas_docker_has_no_context(monkeypatch):
    monkeypatch.setenv("PLEX_TEST_HOST", "192.0.2.1")
    assert plex_sqlite.docker_command(["ps"]) == ["docker", "ps"]


def test_a_failed_run_raises_with_the_message_of_sqlite(tmp_path, monkeypatch):
    monkeypatch.setattr(
        plex_sqlite.subprocess, "run",
        lambda command, **options: subprocess.CompletedProcess(command, 1, stdout="", stderr="Error: near line 3: database is locked"),
    )
    runner = plex_sqlite.SqliteRunner(tmp_path, "/h", "image", "1026:100")
    with pytest.raises(PlexServerError, match="database is locked"):
        plex_sqlite.run_statements(runner, tmp_path / "x.db", ["SELECT 1"])

################################################################################
### The check
################################################################################

def test_the_output_of_a_database_without_a_fault_has_no_problem():
    assert plex_sqlite.read_check_lines(list(plex_sqlite.CLEAN_CHECK_LINES)) == []


def test_a_fault_and_a_missing_part_of_the_check_are_problems():
    lines = [line for line in plex_sqlite.CLEAN_CHECK_LINES if line != "fts fts4_tag_titles_icu: ok"]
    lines[1] = "row 264658 missing from index index_title_sort_icu"
    problems = plex_sqlite.read_check_lines(lines)
    assert "row 264658 missing from index index_title_sort_icu" in problems
    assert "missing result: ok" in problems
    assert "missing result: fts fts4_tag_titles_icu: ok" in problems


def test_the_check_of_the_search_index_does_not_compare_its_text_with_the_titles():
    # The scanner of Plex adds the artist and the album to the text of a track, so the text differs from the title.
    text = " ".join(plex_sqlite.integrity_statements())
    assert "f.title IS NOT m.title" not in text
    assert "integrity-check" in text
