################################################################################
### test_scratch_server.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/scratch_server.py: the settings of the test server, the Docker
### function, the address, the stop, the load, the start, and the finished
### databases. Docker is a fake function, the share is a temporary folder, the
### server is a local stub, and the token is fake.
################################################################################

import subprocess
import time

import pytest

import scratch_server
from plex_api import PlexServerError
from plex_tagger_helper import start_steps, steps_shown
from scratch_server import (
    EMPTY_FOLDER,
    INTEGRITY_CHECK_ARGUMENTS,
    LIBRARY_DATABASE_IN_CONTAINER,
    PREFERENCES_IN_CONTAINER,
    ScratchServer,
    parse_server_settings,
    read_server_settings,
    remove_finished_databases,
    run_docker,
)

from conftest import FAKE_SERVER_ID, FAKE_TOKEN, FakeClock, FakeDocker, FakePlexServer, build_database

DATABASE_NAMES = ["com.plexapp.plugins.library.db", "com.plexapp.plugins.library.blobs.db"]

# A value of PLEX_TEST_HOST in the tests of the container on the NAS
NAS_ADDRESS = "192.168.1.135"


def make_server(server_folder, fake_server, clock=None, **docker_options):
    """Build a ScratchServer on the fake folder with a fake Docker and a fake clock."""
    docker = FakeDocker(fake_server.port, server_folder.database_dir)
    for name, value in docker_options.items():
        setattr(docker, name, value)
    clock = clock or FakeClock()
    server = ScratchServer(server_folder.dir, docker_runner=docker, sleep=clock.sleep, clock=clock.monotonic)
    return server, docker, clock


def make_working_copies(tmp_path):
    """Build the two working copies that a run would load, with different content from the server's files."""
    paths = {
        "library": build_database(tmp_path / "work" / DATABASE_NAMES[0], ["CREATE TABLE new_state (x)"], rows=50),
        "blobs": build_database(tmp_path / "work" / DATABASE_NAMES[1], ["CREATE TABLE new_blobs (x)"]),
    }
    return paths

################################################################################
### Settings
################################################################################

def test_the_settings_are_read_from_preferences(server_folder):
    settings = read_server_settings(server_folder.preferences)
    assert settings.token == FAKE_TOKEN
    assert settings.machine_identifier == FAKE_SERVER_ID


def test_the_settings_do_not_show_the_token(server_folder):
    settings = read_server_settings(server_folder.preferences)
    assert FAKE_TOKEN not in repr(settings)
    assert FAKE_TOKEN not in str(settings)


def test_a_missing_preferences_file_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_server_settings(tmp_path / "Preferences.xml")


@pytest.mark.parametrize("content", [
    '<Preferences ProcessedMachineIdentifier="x" />',
    '<Preferences PlexOnlineToken="secret-token-value" />',
    "this is not xml",
])
def test_a_preferences_file_without_the_values_raises_value_error_without_the_token(tmp_path, content):
    path = tmp_path / "Preferences.xml"
    path.write_text(content)
    with pytest.raises(ValueError) as error:
        read_server_settings(path)
    assert "secret-token-value" not in str(error.value)


def test_a_missing_server_folder_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        ScratchServer(tmp_path / "not-mounted")


def test_the_server_keeps_the_token_for_the_log_filter(server_folder, fake_server):
    server, _, _ = make_server(server_folder, fake_server)
    assert server.token == FAKE_TOKEN
    assert server.client is None

################################################################################
### The Docker function
################################################################################

@pytest.mark.parametrize("arguments", [
    ["rm", "-f", "plex-test"],
    ["stop", "production"],
    ["stop", "-t", "60"],
    ["start"],
    ["port", "other-container", "32400/tcp"],
    ["compose", "down"],
    ["context", "rm", "synology"],
    ["exec", "plex-test", "ls", "/tmp"],
    ["exec", "plex-test", "rm", "-rf", "/tmp/emptyloc"],
    ["exec", "plex-test", "mkdir", "-p", "/volume1/TheLibrary/Audio/new"],
    ["exec", "plex-test", "cat", "/etc/passwd"],
    ["exec", "production", "cat", PREFERENCES_IN_CONTAINER],
    ["exec", "plex-test"],
    ["exec", "plex-test", "/usr/lib/plexmediaserver/Plex SQLite", "/config/x.db", "DROP TABLE metadata_items;"],
    ["exec", "plex-test", "/usr/lib/plexmediaserver/Plex SQLite", LIBRARY_DATABASE_IN_CONTAINER, "PRAGMA integrity_check(30);"],
    ["exec", "production"] + INTEGRITY_CHECK_ARGUMENTS,
    ["inspect", "plex-test"],
    ["inspect", "--format", "{{.Config.Env}}", "plex-test"],
    ["inspect", "--format", "{{.State.StartedAt}}", "production"],
    [],
])
@pytest.mark.parametrize("test_host", ["", NAS_ADDRESS])
def test_a_docker_command_that_is_not_allowed_is_refused_and_not_run(monkeypatch, arguments, test_host):
    if test_host:
        monkeypatch.setenv("PLEX_TEST_HOST", test_host)

    def must_not_run(*args, **kwargs):
        raise AssertionError("subprocess.run was called")

    monkeypatch.setattr(subprocess, "run", must_not_run)
    with pytest.raises(PlexServerError, match="not allowed"):
        run_docker(arguments)


ALLOWED_DOCKER_COMMANDS = [
    ["stop", "-t", "60", "plex-test"],
    ["start", "plex-test"],
    ["port", "plex-test", "32400/tcp"],
    ["context", "inspect", "synology", "--format", "{{.Endpoints.docker.Host}}"],
    ["exec", "plex-test", "cat", PREFERENCES_IN_CONTAINER],
    ["exec", "plex-test", "mkdir", "-p", EMPTY_FOLDER],
    ["inspect", "--format", "{{.State.StartedAt}}", "plex-test"],
    ["exec", "plex-test"] + INTEGRITY_CHECK_ARGUMENTS,
]


def record_docker_commands(monkeypatch):
    """Replace subprocess.run with a function that records the commands, and return the list."""
    seen = []

    def fake_run(command, **kwargs):
        seen.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="output\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return seen


@pytest.mark.parametrize("arguments", ALLOWED_DOCKER_COMMANDS)
def test_an_allowed_docker_command_runs_with_the_context_of_the_nas(monkeypatch, arguments):
    seen = record_docker_commands(monkeypatch)
    assert run_docker(arguments) == "output\n"
    assert seen == [["docker", "--context", "synology"] + arguments]


@pytest.mark.parametrize("arguments", ALLOWED_DOCKER_COMMANDS)
def test_an_allowed_docker_command_runs_with_no_context_when_the_test_host_is_set(monkeypatch, arguments):
    monkeypatch.setenv("PLEX_TEST_HOST", NAS_ADDRESS)
    seen = record_docker_commands(monkeypatch)
    assert run_docker(arguments) == "output\n"
    assert seen == [["docker"] + arguments]


@pytest.mark.parametrize("value", ["", "   "])
def test_an_empty_test_host_counts_as_not_set(monkeypatch, value):
    monkeypatch.setenv("PLEX_TEST_HOST", value)
    seen = record_docker_commands(monkeypatch)
    run_docker(["start", "plex-test"])
    assert seen == [["docker", "--context", "synology", "start", "plex-test"]]


def test_a_failed_docker_command_raises_with_its_message(monkeypatch):
    monkeypatch.setattr(
        subprocess, "run", lambda command, **kw: subprocess.CompletedProcess(command, 1, stdout="", stderr="no such container")
    )
    with pytest.raises(PlexServerError, match="no such container"):
        run_docker(["start", "plex-test"])


def test_a_docker_program_that_is_missing_raises(monkeypatch):
    def missing(command, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(PlexServerError, match="could not run"):
        run_docker(["start", "plex-test"])

################################################################################
### Address
################################################################################

def test_the_address_is_the_host_of_the_context_and_the_port_of_the_container(server_folder, fake_server):
    server, docker, _ = make_server(server_folder, fake_server)
    assert server.find_address() == f"http://127.0.0.1:{fake_server.port}"
    assert docker.commands[0][:2] == ["context", "inspect"]
    assert docker.commands[1] == ["port", "plex-test", "32400/tcp"]


def test_the_address_is_the_test_host_when_it_is_set_and_no_context_is_read(server_folder, fake_server, monkeypatch):
    monkeypatch.setenv("PLEX_TEST_HOST", NAS_ADDRESS)
    server, docker, _ = make_server(server_folder, fake_server)
    assert server.find_address() == f"http://{NAS_ADDRESS}:{fake_server.port}"
    assert docker.commands == [["port", "plex-test", "32400/tcp"]]


def test_the_production_port_is_refused(server_folder, fake_server):
    server, _, _ = make_server(server_folder, fake_server, port=32400)
    with pytest.raises(PlexServerError, match="production"):
        server.find_address()


def test_the_production_port_is_refused_when_the_test_host_is_set(server_folder, fake_server, monkeypatch):
    monkeypatch.setenv("PLEX_TEST_HOST", NAS_ADDRESS)
    server, _, _ = make_server(server_folder, fake_server, port=32400)
    with pytest.raises(PlexServerError, match="production"):
        server.find_address()


def test_a_container_without_a_port_is_refused(server_folder):
    server = ScratchServer(server_folder.dir, docker_runner=lambda a: "" if a[0] == "port" else "ssh://x@127.0.0.1")
    with pytest.raises(PlexServerError, match="port"):
        server.find_address()


def test_a_context_without_a_host_is_refused(server_folder):
    server = ScratchServer(server_folder.dir, docker_runner=lambda a: "unix:///var/run/docker.sock")
    with pytest.raises(PlexServerError, match="host"):
        server.find_address()

################################################################################
### Stop
################################################################################

def test_a_clean_stop_runs_docker_stop_with_60_seconds(server_folder, fake_server):
    server, docker, _ = make_server(server_folder, fake_server)
    server.stop()
    assert docker.commands == [["stop", "-t", "60", "plex-test"]]


def test_a_wal_file_that_stays_after_the_stop_fails_the_run(server_folder, fake_server):
    server, _, clock = make_server(server_folder, fake_server, leave_wal_after_stop=True)
    with pytest.raises(PlexServerError, match="clean stop"):
        server.stop()
    assert clock.now >= 120


def test_the_error_of_a_stop_with_a_wal_file_names_the_file(server_folder, fake_server):
    server, _, _ = make_server(server_folder, fake_server, leave_wal_after_stop=True)
    with pytest.raises(PlexServerError, match="com.plexapp.plugins.library.db-wal"):
        server.stop()


def test_a_stop_that_does_not_need_a_clean_folder_returns_with_a_warning_and_does_not_wait(
    server_folder, fake_server, caplog
):
    server, docker, clock = make_server(server_folder, fake_server, leave_wal_after_stop=True)
    server.stop(require_clean=False)
    assert docker.commands == [["stop", "-t", "60", "plex-test"]]
    assert clock.now == 0
    assert "com.plexapp.plugins.library.db-wal" in caplog.text
    assert "removes them when it loads the databases" in caplog.text


def test_a_stop_that_does_not_need_a_clean_folder_says_nothing_when_the_folder_is_clean(server_folder, fake_server, caplog):
    server, _, _ = make_server(server_folder, fake_server)
    server.stop(require_clean=False)
    assert "not complete" not in caplog.text


def test_the_leftover_names_do_not_include_the_database_files_or_the_folders_of_synology(server_folder, fake_server):
    (server_folder.database_dir / "@eaDir").mkdir()
    (server_folder.database_dir / "com.plexapp.plugins.library.db-shm").write_bytes(b"x")
    server, _, _ = make_server(server_folder, fake_server)
    assert server.leftover_names() == ["com.plexapp.plugins.library.db-shm"]


def test_a_folder_that_synology_makes_does_not_fail_the_stop(server_folder, fake_server):
    (server_folder.database_dir / "@eaDir").mkdir()
    server, docker, _ = make_server(server_folder, fake_server)
    server.stop()
    assert server.folder_is_clean()


def test_a_wal_file_beside_a_synology_folder_still_fails_the_stop(server_folder, fake_server):
    (server_folder.database_dir / "@eaDir").mkdir()
    (server_folder.database_dir / "com.plexapp.plugins.library.db-wal").write_bytes(b"leftover")
    server, _, _ = make_server(server_folder, fake_server)
    assert not server.folder_is_clean()


def test_a_wal_file_that_goes_away_after_a_while_is_accepted(server_folder, fake_server):
    server, docker, clock = make_server(server_folder, fake_server, leave_wal_after_stop=True)
    wal = server_folder.database_dir / "com.plexapp.plugins.library.db-wal"
    polls = []

    def sleep_and_clear(seconds):
        polls.append(seconds)
        clock.sleep(seconds)
        if len(polls) == 2:
            wal.unlink()

    server.sleep = sleep_and_clear
    server.stop()
    assert len(polls) == 2


def test_a_missing_database_file_fails_the_stop(server_folder, fake_server):
    (server_folder.database_dir / DATABASE_NAMES[1]).unlink()
    server, _, _ = make_server(server_folder, fake_server)
    with pytest.raises(PlexServerError):
        server.stop()

################################################################################
### Load
################################################################################

def test_load_replaces_the_databases_and_removes_the_old_wal_and_shm_files(server_folder, fake_server, tmp_path):
    for name in DATABASE_NAMES:
        for suffix in ("-wal", "-shm"):
            (server_folder.database_dir / (name + suffix)).write_bytes(b"old")
    copies = make_working_copies(tmp_path)
    server, _, _ = make_server(server_folder, fake_server)
    server.load_databases(copies)
    assert sorted(path.name for path in server_folder.database_dir.iterdir()) == sorted(DATABASE_NAMES)
    assert (server_folder.database_dir / DATABASE_NAMES[0]).read_bytes() == copies["library"].read_bytes()
    assert (server_folder.database_dir / DATABASE_NAMES[1]).read_bytes() == copies["blobs"].read_bytes()


def test_a_copy_with_the_wrong_size_fails_the_load(server_folder, fake_server, tmp_path, monkeypatch):
    def short_copy(source, dest, **keywords):
        dest.write_bytes(source.read_bytes()[:100])

    monkeypatch.setattr(scratch_server, "copy_file", short_copy)
    server, _, _ = make_server(server_folder, fake_server)
    with pytest.raises(PlexServerError, match="size"):
        server.load_databases(make_working_copies(tmp_path))


def test_a_failed_copy_leaves_no_part_file(server_folder, fake_server, tmp_path, monkeypatch):
    def broken_copy(source, dest, **keywords):
        dest.with_name(dest.name + ".part").write_bytes(b"half")
        raise OSError("the share went away")

    monkeypatch.setattr(scratch_server, "copy_file", broken_copy)
    server, _, _ = make_server(server_folder, fake_server)
    with pytest.raises(OSError):
        server.load_databases(make_working_copies(tmp_path))
    assert not list(server_folder.database_dir.glob("*.part"))

################################################################################
### Start
################################################################################

def test_start_waits_through_503_answers_and_builds_the_client(server_folder):
    stub = FakePlexServer(unavailable_answers=3)
    try:
        server, docker, _ = make_server(server_folder, stub)
        server.start_and_wait()
        assert docker.verbs() == ["start", "context", "port", "exec"]
        assert docker.commands[3] == ["exec", "plex-test", "cat", PREFERENCES_IN_CONTAINER]
        assert server.client is not None and server.client.token == FAKE_TOKEN
        # Three 503 answers, one good answer, and the identity check.
        assert [path for _, path, _ in stub.requests].count("/identity") == 5
        assert all("X-Plex-Token" not in headers for _, _, headers in stub.requests)
    finally:
        stub.stop()


def test_the_client_has_no_database_file_outside_the_container_on_the_nas(server_folder):
    stub = FakePlexServer()
    try:
        server, _, _ = make_server(server_folder, stub)
        server.start_and_wait()
        assert server.client.database_file is None
    finally:
        stub.stop()


def test_the_client_reads_the_counts_from_the_database_file_in_the_container_on_the_nas(server_folder, monkeypatch):
    monkeypatch.setenv("PLEX_TEST_HOST", NAS_ADDRESS)
    stub = FakePlexServer()
    try:
        server, _, _ = make_server(server_folder, stub)
        # The test host of the NAS is not reachable from a test, so the stub is reached at the local address.
        monkeypatch.setattr(server, "find_address", lambda: f"http://127.0.0.1:{stub.port}")
        server.start_and_wait()
        assert server.client.database_file == server_folder.database_dir / DATABASE_NAMES[0]
    finally:
        stub.stop()


def test_the_client_of_the_server_reads_the_errors_of_sqlite_from_the_log_of_the_server(server_folder):
    stub = FakePlexServer()
    try:
        server, _, _ = make_server(server_folder, stub)
        server.start_and_wait()
        assert server.client.error_reader == server.sqlite_error_lines
    finally:
        stub.stop()


def test_start_stops_when_the_server_reports_another_identifier(server_folder):
    stub = FakePlexServer(machine_identifier="production-id")
    try:
        server, _, _ = make_server(server_folder, stub)
        with pytest.raises(PlexServerError, match="Wrong server"):
            server.start_and_wait()
        assert server.client is None
    finally:
        stub.stop()


def test_start_fails_when_the_server_never_answers(server_folder, closed_server_url):
    stub_port = int(closed_server_url.rsplit(":", 1)[1])
    docker = FakeDocker(stub_port, server_folder.database_dir)
    clock = FakeClock()
    server = ScratchServer(server_folder.dir, docker_runner=docker, sleep=clock.sleep, clock=clock.monotonic)
    with pytest.raises(PlexServerError, match="Waited"):
        server.start_and_wait()
    assert clock.now >= 900


def test_start_refuses_the_production_port_before_it_sends_any_request(server_folder, fake_server):
    server, docker, _ = make_server(server_folder, fake_server, port=32400)
    with pytest.raises(PlexServerError, match="production"):
        server.start_and_wait()
    assert fake_server.requests == []


def test_a_stopped_container_has_no_port_until_it_is_started(server_folder, fake_server):
    """Docker reports no port for a stopped container, as the real one does."""
    state = {"running": False}

    def docker(arguments):
        if arguments[0] == "start":
            state["running"] = True
        if arguments[0] == "port":
            return f"0.0.0.0:{fake_server.port}\n" if state["running"] else ""
        if arguments[0] == "exec":
            return server_folder.preferences.read_text()
        return "ssh://someone@127.0.0.1\n"

    server = ScratchServer(server_folder.dir, docker_runner=docker)
    server.sleep = lambda seconds: None
    server.start_and_wait()
    assert server.client is not None

################################################################################
### Finished databases
################################################################################

def test_the_finished_databases_are_copied_and_checked(server_folder, fake_server, tmp_path):
    server, _, _ = make_server(server_folder, fake_server)
    finished = tmp_path / "out" / "finished"
    server.write_finished_databases(finished)
    assert sorted(path.name for path in finished.iterdir()) == sorted(DATABASE_NAMES)
    for name in DATABASE_NAMES:
        assert (finished / name).read_bytes() == (server_folder.database_dir / name).read_bytes()


def test_no_finished_databases_are_written_unless_the_server_is_clean(server_folder, fake_server, tmp_path):
    (server_folder.database_dir / "com.plexapp.plugins.library.db-wal").write_bytes(b"x")
    server, _, _ = make_server(server_folder, fake_server)
    with pytest.raises(PlexServerError, match="not stopped cleanly"):
        server.write_finished_databases(tmp_path / "finished")
    assert not (tmp_path / "finished").exists()


def test_a_copy_that_fails_its_check_is_deleted(server_folder, fake_server, tmp_path):
    path = server_folder.database_dir / DATABASE_NAMES[1]
    build_database(path, ["CREATE TABLE blobs (x)"], rows=2000)
    path.write_bytes(path.read_bytes()[:20000])
    server, _, _ = make_server(server_folder, fake_server)
    with pytest.raises(ValueError):
        server.write_finished_databases(tmp_path / "finished")
    assert not (tmp_path / "finished" / DATABASE_NAMES[1]).exists()


def test_old_finished_databases_are_removed(tmp_path):
    finished = tmp_path / "finished"
    finished.mkdir()
    for name in DATABASE_NAMES:
        (finished / name).write_bytes(b"old")
    (finished / "notes.txt").write_text("keep")
    remove_finished_databases(finished)
    assert [path.name for path in finished.iterdir()] == ["notes.txt"]


def make_library_folder(folder):
    """A library folder: the catalog, a log of another tool, a file that starts like a database name, and music."""
    (folder / "Artist" / "Album").mkdir(parents=True)
    kept = {
        folder / "catalog.db": b"catalog",
        folder / "standardize.log": b"log",
        folder / "com.plexapp.plugins.library.db.bak": b"backup",
        folder / "com.plexapp.plugins.library.blobs.db-journal": b"journal",
        folder / "Artist" / "Album" / "01.flac": b"music",
        folder / "Artist" / "com.plexapp.plugins.library.db": b"same name in a subfolder",
    }
    for path, content in kept.items():
        path.write_bytes(content)
    return kept


def test_only_the_two_databases_and_their_side_files_are_removed_from_a_library_folder(tmp_path):
    kept = make_library_folder(tmp_path)
    for name in DATABASE_NAMES:
        for suffix in ("", "-wal", "-shm"):
            (tmp_path / (name + suffix)).write_bytes(b"old")
    remove_finished_databases(tmp_path)
    assert {path: path.read_bytes() for path in kept} == kept
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(
        ["Artist", "catalog.db", "standardize.log", "com.plexapp.plugins.library.db.bak",
         "com.plexapp.plugins.library.blobs.db-journal"]
    )


def test_the_finished_databases_are_written_into_a_library_folder_and_no_other_file_is_removed(
    server_folder, fake_server, tmp_path
):
    server, _, _ = make_server(server_folder, fake_server)
    kept = make_library_folder(tmp_path)
    # Files of an older finished pair: the new pair replaces them, and the side files are removed.
    (tmp_path / DATABASE_NAMES[0]).write_bytes(b"old")
    (tmp_path / (DATABASE_NAMES[0] + "-wal")).write_bytes(b"old")
    (tmp_path / (DATABASE_NAMES[0] + "-shm")).write_bytes(b"old")
    server.write_finished_databases(tmp_path)
    assert {path: path.read_bytes() for path in kept} == kept
    for name in DATABASE_NAMES:
        assert (tmp_path / name).read_bytes() == (server_folder.database_dir / name).read_bytes()
    assert not (tmp_path / (DATABASE_NAMES[0] + "-wal")).exists()
    assert not (tmp_path / (DATABASE_NAMES[0] + "-shm")).exists()
    # No temporary file is left either.
    assert not list(tmp_path.glob("*.part"))


################################################################################
### Settings in the container, the empty folder, and the database out of the server
################################################################################

def test_the_settings_are_parsed_from_the_text_of_preferences():
    settings = parse_server_settings('<Preferences PlexOnlineToken="abc" ProcessedMachineIdentifier="id1" />', "x")
    assert (settings.token, settings.machine_identifier) == ("abc", "id1")


@pytest.mark.parametrize("text", ["", "not xml", '<Preferences ProcessedMachineIdentifier="id1" />'])
def test_a_text_that_is_not_preferences_raises_value_error_with_the_source(text):
    with pytest.raises(ValueError, match="somewhere"):
        parse_server_settings(text, "somewhere")


def test_start_uses_the_settings_in_the_container_not_the_file_on_the_share(server_folder, fake_server):
    # The file on the share is wrong, as it can be after a restart. The container holds the right one.
    docker_text = (
        f'<Preferences PlexOnlineToken="{FAKE_TOKEN}" ProcessedMachineIdentifier="{FAKE_SERVER_ID}" />'
    )
    server, docker, _ = make_server(server_folder, fake_server)
    server_folder.preferences.write_text('<Preferences PlexOnlineToken="stale" ProcessedMachineIdentifier="stale" />')
    docker.preferences.write_text(docker_text)
    server.start_and_wait()
    assert server.client.token == FAKE_TOKEN and server.settings.machine_identifier == FAKE_SERVER_ID


def test_the_empty_folder_is_made_in_the_container(server_folder, fake_server):
    server, docker, _ = make_server(server_folder, fake_server)
    assert server.make_empty_folder() == "/tmp/emptyloc"
    assert docker.commands == [["exec", "plex-test", "mkdir", "-p", "/tmp/emptyloc"]]


def test_the_database_is_copied_out_of_a_clean_server(server_folder, fake_server, tmp_path):
    server, _, _ = make_server(server_folder, fake_server)
    server.fetch_database("library", tmp_path / "out" / "copy.db")
    source = server_folder.database_dir / "com.plexapp.plugins.library.db"
    assert (tmp_path / "out" / "copy.db").read_bytes() == source.read_bytes()


def test_the_database_is_not_copied_out_of_a_server_that_is_not_clean(server_folder, fake_server, tmp_path):
    (server_folder.database_dir / "com.plexapp.plugins.library.db-wal").write_bytes(b"x")
    server, _, _ = make_server(server_folder, fake_server)
    with pytest.raises(PlexServerError, match="not stopped cleanly"):
        server.fetch_database("library", tmp_path / "copy.db")
    assert not (tmp_path / "copy.db").exists()


def test_load_can_replace_one_database_and_leaves_the_other(server_folder, fake_server, tmp_path):
    server, _, _ = make_server(server_folder, fake_server)
    blobs = server_folder.database_dir / "com.plexapp.plugins.library.blobs.db"
    before = blobs.read_bytes()
    new = build_database(tmp_path / "new.db", ["CREATE TABLE fresh (x)"])
    server.load_databases({"library": new})
    assert (server_folder.database_dir / "com.plexapp.plugins.library.db").read_bytes() == new.read_bytes()
    assert blobs.read_bytes() == before


################################################################################
### The count of the items that Plex marks as deleted
################################################################################

MARK = "DEBUG - [Req#6f] Soft-deleting media item {}.\n"
OTHER = "DEBUG - Request: GET /identity\n"


def write_log(path, numbers, other=1):
    path.write_text("".join(OTHER * other + "".join(MARK.format(n) for n in numbers)), encoding="utf-8")


def append_log(path, numbers):
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("".join(MARK.format(n) for n in numbers))


def test_the_counter_counts_only_the_lines_written_after_it_was_made(tmp_path):
    log = tmp_path / "Plex Media Server.log"
    write_log(log, range(5))
    counter = scratch_server.SoftDeleteCounter(tmp_path)
    assert counter.update() == 0
    append_log(log, range(5, 12))
    assert counter.update() == 7
    assert counter.update() == 7


def test_the_counter_does_not_count_a_line_that_is_not_complete_yet(tmp_path):
    log = tmp_path / "Plex Media Server.log"
    write_log(log, [])
    counter = scratch_server.SoftDeleteCounter(tmp_path)
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(MARK.format(1) + "DEBUG - [Req#6f] Soft-deleting me")
    assert counter.update() == 1
    with open(log, "a", encoding="utf-8") as handle:
        handle.write("dia item 2.\n")
    assert counter.update() == 2


def test_the_counter_follows_the_log_through_one_rotation(tmp_path):
    log = tmp_path / "Plex Media Server.log"
    write_log(log, [])
    counter = scratch_server.SoftDeleteCounter(tmp_path)
    append_log(log, range(10))
    assert counter.update() == 10
    append_log(log, range(10, 15))
    log.rename(tmp_path / "Plex Media Server.1.log")
    write_log(log, range(15, 18))
    assert counter.update() == 18
    assert counter.update() == 18


def test_the_counter_follows_the_log_through_two_rotations_between_two_reads(tmp_path):
    log = tmp_path / "Plex Media Server.log"
    write_log(log, [])
    counter = scratch_server.SoftDeleteCounter(tmp_path)
    append_log(log, range(4))
    log.rename(tmp_path / "Plex Media Server.2.log")
    write_log(tmp_path / "Plex Media Server.1.log", range(4, 9))
    write_log(log, range(9, 11))
    assert counter.update() == 11


def test_the_counter_follows_a_log_that_is_copied_and_emptied(tmp_path):
    log = tmp_path / "Plex Media Server.log"
    write_log(log, [])
    counter = scratch_server.SoftDeleteCounter(tmp_path)
    append_log(log, range(6))
    assert counter.update() == 6
    append_log(log, range(6, 9))
    (tmp_path / "Plex Media Server.1.log").write_bytes(log.read_bytes())
    log.write_text(OTHER, encoding="utf-8")
    append_log(log, range(9, 10))
    assert counter.update() == 10


def test_the_counter_needs_the_log(tmp_path):
    with pytest.raises(OSError):
        scratch_server.SoftDeleteCounter(tmp_path)


def test_the_counter_keeps_the_same_file_when_the_share_gives_a_new_inode_number_at_each_call(tmp_path, monkeypatch):
    log = tmp_path / "Plex Media Server.log"
    write_log(log, [])
    counter = scratch_server.SoftDeleteCounter(tmp_path)
    append_log(log, range(5))
    numbers = iter(range(10 ** 6))
    monkeypatch.setattr(scratch_server.SoftDeleteCounter, "stat_of", staticmethod(lambda path: (1, next(numbers))))
    assert counter.update() == 5
    append_log(log, range(5, 8))
    assert counter.update() == 8


def test_the_watch_reads_the_log_in_a_thread_until_the_block_ends(tmp_path):
    log = tmp_path / "Plex Media Server.log"
    write_log(log, [])
    counter = scratch_server.SoftDeleteCounter(tmp_path)
    with counter.watch(seconds=0.02):
        append_log(log, range(3))
        deadline = time.time() + 5
        while counter.total < 3 and time.time() < deadline:
            time.sleep(0.02)
    assert counter.total == 3


################################################################################
### Restart and start time (the scan step restarts the server between rounds)
################################################################################

def test_the_start_time_is_read_from_docker_and_changes_at_each_start(server_folder, fake_server):
    server, docker, _ = make_server(server_folder, fake_server)
    first = server.started_at()
    server.start_container()
    assert server.started_at() != first
    assert docker.commands[0] == ["inspect", "--format", "{{.State.StartedAt}}", "plex-test"]


def test_a_restart_stops_waits_for_a_clean_folder_starts_and_replaces_the_client_with_no_numbered_step(server_folder, fake_server):
    server, docker, _ = make_server(server_folder, fake_server)
    server.start_container()
    old_client = server.client
    docker.commands.clear()
    start_steps(5)
    server.restart()
    assert docker.verbs() == ["stop", "start", "context", "port", "exec"]
    assert server.client is not None and server.client is not old_client
    assert steps_shown() == 0


def test_a_restart_fails_when_a_wal_file_stays_after_the_stop(server_folder, fake_server):
    server, docker, _ = make_server(server_folder, fake_server, leave_wal_after_stop=True)
    with pytest.raises(PlexServerError, match="clean stop"):
        server.restart()


################################################################################
### The check of the library database, and the errors of SQLite in the log
################################################################################

def test_the_check_of_the_library_database_reads_only_and_gives_the_faults(server_folder, fake_server):
    server, _, _ = make_server(server_folder, fake_server)
    calls = []

    def runner(arguments):
        calls.append(arguments)
        return "row 1452480 missing from index index_metadata_items_on_title_sort\n\nwrong # of entries in index index_x\n"

    server.run_docker = runner
    assert server.check_library_database() == [
        "row 1452480 missing from index index_metadata_items_on_title_sort", "wrong # of entries in index index_x",
    ]
    assert calls == [["exec", "plex-test"] + INTEGRITY_CHECK_ARGUMENTS]
    assert INTEGRITY_CHECK_ARGUMENTS[1] == "-readonly"


def test_the_check_of_the_library_database_gets_a_long_time_to_run(monkeypatch):
    seen = {}

    def fake_run(command, **kwargs):
        seen["timeout"] = kwargs["timeout"]
        return subprocess.CompletedProcess(command, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    run_docker(["exec", "plex-test"] + INTEGRITY_CHECK_ARGUMENTS)
    assert seen["timeout"] == scratch_server.INTEGRITY_SECONDS


def test_the_errors_of_sqlite_are_read_from_the_log_of_the_server(server_folder, fake_server):
    server, _, _ = make_server(server_folder, fake_server)
    server.log_dir.mkdir(parents=True, exist_ok=True)
    lines = [f"Dec 20, 2026 15:09:{i:02d}.000 [1] ERROR - [Req#1] SQLITE3:0x208, 779, index corruption at line {i}" for i in range(10)]
    (server.log_dir / "Plex Media Server.log").write_text("DEBUG - fine\n" + "\n".join(lines) + "\nDEBUG - fine\n")
    found = server.sqlite_error_lines()
    assert len(found) == scratch_server.SQLITE_ERROR_LINES
    assert found[-1].endswith("index corruption at line 9")


def test_a_log_without_an_error_of_sqlite_gives_no_lines_and_a_missing_log_is_no_error(server_folder, fake_server):
    server, _, _ = make_server(server_folder, fake_server)
    server.log_dir.mkdir(parents=True, exist_ok=True)
    assert server.sqlite_error_lines() == []
    (server.log_dir / "Plex Media Server.log").write_text("DEBUG - fine\n")
    assert server.sqlite_error_lines() == []
