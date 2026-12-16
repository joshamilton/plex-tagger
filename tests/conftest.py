################################################################################
### conftest.py
### Copyright (c) 2026, Joshua J. Hamilton
### Shared test setup: small fake SQLite databases in a temporary folder, a
### local HTTP stub that answers like a Plex server (/identity, one item, and the
### merge call), a fake Docker function and a fake folder of the test server, and
### a helper that runs the main function of plex_tagger.py. No test uses the NAS
### or a Plex server, and every token in a test is fake.
################################################################################

################################################################################
### Import packages
################################################################################

import json
import logging
import sqlite3
import sys
import threading
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Optional

import pytest

import plex_tagger
import plex_tagger_helper
import scratch_server

################################################################################
### Constants
################################################################################

FAKE_TOKEN = "FAKE-TOKEN-0123456789"
FAKE_SERVER_ID = "fake-server-id-aaaa"

# Fast waits for the tests that start the fake test server.
TEST_POLL_SECONDS = 0.01
TEST_WAIT_SECONDS = 0.3

# The folders of the fake Plex library database: one section per music library,
# and two sections that are not music.
FAKE_SECTIONS = [
    (3, 2, "/volume1/TheLibrary/Video/TV Shows"),
    (8, 8, "/volume1/TheLibrary/Audio/Lossy"),
    (10, 8, "/volume1/TheLibrary/Audio/Lossless"),
    (13, 1, "/volume1/TheLibrary/pr0n/VR"),
]

################################################################################
### Logging
################################################################################

@pytest.fixture(autouse=True)
def reset_root_logger():
    """Restore the root logger after each test.

    setup_logging uses logging.basicConfig, which changes the root logger.
    """
    original_handlers = logging.root.handlers[:]
    original_level = logging.root.level
    yield
    for handler in logging.root.handlers:
        if handler not in original_handlers:
            handler.close()
    logging.root.handlers = original_handlers
    logging.root.setLevel(original_level)

@pytest.fixture(autouse=True)
def clear_test_host(monkeypatch):
    """Start every test with no PLEX_TEST_HOST, which is set in the container on the NAS.

    A test of the container setting sets it with monkeypatch.setenv.
    """
    monkeypatch.delenv(scratch_server.TEST_HOST_VARIABLE, raising=False)

@pytest.fixture(autouse=True)
def reset_steps():
    """Start every test with no numbered run, and leave none behind."""
    plex_tagger_helper.start_steps(0)
    yield
    plex_tagger_helper.start_steps(0)

################################################################################
### Fake databases
################################################################################

def build_database(path: Path, statements: list[str], rows: int = 0) -> Path:
    """Build a small SQLite file.

    Args:
        path: The file to create
        statements: SQL statements to run
        rows: Number of filler rows, so that the file has many pages

    Returns:
        The path
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    connection = sqlite3.connect(path)
    for statement in statements:
        connection.execute(statement)
    if rows:
        connection.execute("CREATE TABLE filler (id INTEGER PRIMARY KEY, text TEXT)")
        connection.executemany("INSERT INTO filler (text) VALUES (?)", [("x" * 200,)] * rows)
    connection.commit()
    connection.close()
    return path


@pytest.fixture
def make_library_database() -> Callable[..., Path]:
    """Return a function that builds a fake Plex library database."""

    def make(path: Path, sections: Optional[list[tuple]] = None, rows: int = 0) -> Path:
        statements = [
            "CREATE TABLE library_sections (id INTEGER PRIMARY KEY, section_type INTEGER)",
            "CREATE TABLE section_locations (id INTEGER PRIMARY KEY, library_section_id INTEGER, root_path TEXT)",
            "CREATE TABLE metadata_items (id INTEGER PRIMARY KEY, library_section_id INTEGER, parent_id INTEGER, "
            "metadata_type INTEGER, title TEXT)",
        ]
        for section_id, section_type, root_path in FAKE_SECTIONS if sections is None else sections:
            statements.append(f"INSERT INTO library_sections VALUES ({section_id}, {section_type})")
            statements.append(f"INSERT INTO section_locations (library_section_id, root_path) VALUES ({section_id}, '{root_path}')")
        return build_database(path, statements, rows)

    return make


@pytest.fixture
def make_catalog_database() -> Callable[..., Path]:
    """Return a function that builds a fake catalog database."""

    def make(path: Path, tracks: int = 3) -> Path:
        statements = ["CREATE TABLE tracks (path TEXT, title TEXT)"]
        for number in range(tracks):
            statements.append(f"INSERT INTO tracks VALUES ('/music/Lossless/A/B/{number}.flac', 'T{number}')")
        return build_database(path, statements)

    return make


@pytest.fixture
def source_tree(tmp_path, make_library_database, make_catalog_database) -> dict[str, Path]:
    """Build fake source folders (NAS stand-ins) and the argument values for working folders.

    Returns:
        The folders, by key: source, catalog_source, dir (the Lossless library folder with its catalog), lossy_dir
        (the Lossy library folder with its catalog), data, catalog, output, log
    """
    source = tmp_path / "nas" / "Databases"
    catalog_source = tmp_path / "nas" / "Audio"
    make_library_database(source / "com.plexapp.plugins.library.db")
    build_database(source / "com.plexapp.plugins.library.blobs.db", ["CREATE TABLE blobs (id INTEGER PRIMARY KEY, blob BLOB)"])
    make_catalog_database(catalog_source / "Lossless" / "catalog.db")
    make_catalog_database(catalog_source / "Lossy" / "catalog.db")
    return {
        "source": source,
        "catalog_source": catalog_source,
        "dir": catalog_source / "Lossless",
        "lossy_dir": catalog_source / "Lossy",
        "data": tmp_path / "work" / "plex_db",
        "catalog": tmp_path / "work" / "catalogs",
        "output": tmp_path / "work" / "report",
        "log": tmp_path / "work" / "plex_tagger.log",
    }

################################################################################
### HTTP stub
################################################################################

class FakePlexServer:
    """A local HTTP server that answers like a Plex server, in a thread.

    It answers /identity (after some 503 answers, like a starting server),
    GET /library/metadata/<id> for the artists it holds, and the merge call.

    Attributes:
        machine_identifier: The identifier the server reports
        unavailable_answers: How many /identity requests still get 503
        artists: The artists it holds, by row id: (title, section id)
        merge_removes: False makes the merge call answer 200 and change nothing
        merge_status: The status of the answer to the merge call
        requests: The (method, path, headers) of every request received
        canned: Answers for other requests, by (method, path without the query): (status, JSON body)
        url: The address of the server
    """

    def __init__(self, machine_identifier: Optional[str] = FAKE_SERVER_ID, unavailable_answers: int = 0) -> None:
        """Start the server on a free port of the local machine.

        Args:
            machine_identifier: The identifier the server reports
            unavailable_answers: How many /identity requests answer 503 before the first good answer
        """
        self.machine_identifier = machine_identifier
        self.unavailable_answers = unavailable_answers
        self.artists: dict[int, tuple[str, int]] = {}
        self.merge_removes = True
        self.merge_status = 200
        self.requests: list[tuple[str, str, dict]] = []
        self.canned: dict[tuple[str, str], tuple[int, dict]] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def send_json(self, status: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def send_empty(self, status: int) -> None:
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def answer_canned(self, method: str) -> bool:
                path = self.path.partition("?")[0]
                if (method, path) not in outer.canned:
                    return False
                status, body = outer.canned[(method, path)]
                self.send_json(status, body) if body is not None else self.send_empty(status)
                return True

            def do_GET(self):
                outer.requests.append(("GET", self.path, dict(self.headers)))
                if self.answer_canned("GET"):
                    return
                if self.path == "/identity":
                    if outer.unavailable_answers > 0:
                        outer.unavailable_answers -= 1
                        self.send_empty(503)
                    else:
                        self.send_json(200, {"MediaContainer": {"machineIdentifier": outer.machine_identifier}})
                elif self.path.startswith("/library/metadata/"):
                    row_id = int(self.path.rsplit("/", 1)[-1])
                    if row_id in outer.artists:
                        title, section = outer.artists[row_id]
                        item = {"ratingKey": str(row_id), "type": "artist", "title": title}
                        self.send_json(200, {"MediaContainer": {"size": 1, "librarySectionID": section, "Metadata": [item]}})
                    else:
                        self.send_empty(404)
                else:
                    self.send_empty(404)

            def do_POST(self):
                outer.requests.append(("POST", self.path, dict(self.headers)))
                if not self.answer_canned("POST"):
                    self.send_empty(404)

            def do_DELETE(self):
                outer.requests.append(("DELETE", self.path, dict(self.headers)))
                if not self.answer_canned("DELETE"):
                    self.send_empty(404)

            def do_PUT(self):
                outer.requests.append(("PUT", self.path, dict(self.headers)))
                if self.answer_canned("PUT"):
                    return
                path, _, query = self.path.partition("?")
                parts = path.split("/")
                if len(parts) == 5 and parts[1:3] == ["library", "metadata"] and parts[4] == "merge":
                    if outer.merge_status == 200 and outer.merge_removes:
                        for other in query.removeprefix("ids=").split(","):
                            outer.artists.pop(int(other), None)
                    self.send_empty(outer.merge_status)
                else:
                    self.send_empty(404)

            def log_message(self, format, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        """Stop the server and free its port."""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


@pytest.fixture
def fake_server():
    """Start a fake Plex server for one test."""
    server = FakePlexServer()
    yield server
    server.stop()


@pytest.fixture
def closed_server_url() -> str:
    """The address of a local port where nothing answers."""
    server = FakePlexServer()
    url = server.url
    server.stop()
    return url

################################################################################
### Fake test server (Docker and the folder of the test server)
################################################################################

class FakeDocker:
    """A stand-in for scratch_server.run_docker. It records the commands.

    Attributes:
        commands: The arguments of every command received
        port: The port that "docker port" reports while the container runs
        running: Whether the container runs (a stopped container reports no port)
        leave_wal_after_stop: True leaves a -wal file next to the database after "stop"
        database_dir: The Databases folder of the fake test server
    """

    def __init__(self, port: int, database_dir: Path) -> None:
        """Keep the port and the folder.

        Args:
            port: The port that "docker port" reports
            database_dir: The Databases folder of the fake test server. Its Preferences.xml is two folders up.
        """
        self.commands: list[list[str]] = []
        self.port = port
        self.database_dir = database_dir
        self.preferences = database_dir.parent.parent / scratch_server.PREFERENCES_FILE
        self.leave_wal_after_stop = False
        self.running = True
        self.starts = 0

    def __call__(self, arguments: list[str]) -> str:
        self.commands.append(list(arguments))
        if arguments[:2] == ["context", "inspect"]:
            return "ssh://someone@127.0.0.1\n"
        if arguments[0] == "exec" and arguments[2] == "cat":
            # The utility reads Preferences.xml in the container (the view on the share can be empty).
            return self.preferences.read_text() if self.preferences.exists() else ""
        if arguments[0] == "exec":
            return ""
        if arguments[0] == "inspect":
            # The start time of the container; it changes at every start.
            return f"2026-12-17T10:00:0{self.starts}Z\n"
        if arguments[0] == "start":
            self.starts += 1
            self.running = True
        if arguments[0] == "stop":
            self.running = False
        if arguments[0] == "port":
            # Docker reports no port for a stopped container.
            return f"0.0.0.0:{self.port}\n[::]:{self.port}\n" if self.running else ""
        if arguments[0] == "stop" and self.leave_wal_after_stop:
            (self.database_dir / "com.plexapp.plugins.library.db-wal").write_bytes(b"leftover")
        return ""

    def verbs(self) -> list[str]:
        """The first word of each command, in order."""
        return [command[0] for command in self.commands]


def make_server_folder(root: Path, token: str = FAKE_TOKEN, identifier: str = FAKE_SERVER_ID) -> SimpleNamespace:
    """Build the folder of a fake test server: Preferences.xml and two database files.

    Args:
        root: The folder of the test server (it holds config/)
        token: The token in Preferences.xml
        identifier: The machine identifier in Preferences.xml

    Returns:
        The folder (dir), its Databases folder (database_dir), and Preferences.xml (preferences)
    """
    server_folder = root / scratch_server.SERVER_FOLDER
    database_dir = server_folder / scratch_server.DATABASE_FOLDER
    database_dir.mkdir(parents=True)
    preferences = server_folder / scratch_server.PREFERENCES_FILE
    preferences.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<Preferences PlexOnlineToken="{token}" ProcessedMachineIdentifier="{identifier}" />\n'
    )
    build_database(database_dir / "com.plexapp.plugins.library.db", ["CREATE TABLE old_state (x)"])
    build_database(database_dir / "com.plexapp.plugins.library.blobs.db", ["CREATE TABLE old_blobs (x)"])
    return SimpleNamespace(dir=root, database_dir=database_dir, preferences=preferences)


class FakeClock:
    """A clock that moves only when a program sleeps, so that waits take no real time."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def server_folder(tmp_path) -> SimpleNamespace:
    """A fake folder of the test server in a temporary folder."""
    return make_server_folder(tmp_path / "docker" / "plex-test")


@pytest.fixture
def scratch_setup(server_folder, fake_server, monkeypatch) -> SimpleNamespace:
    """Make plex_tagger.py control the fake test server: a fake Docker, and short waits.

    Returns:
        The fake folder (dir, database_dir), the fake Docker (docker), the stub (server), and
        the options to add to a run (arguments)
    """
    docker = FakeDocker(fake_server.port, server_folder.database_dir)
    monkeypatch.setattr(scratch_server, "run_docker", docker)
    monkeypatch.setattr(scratch_server, "POLL_SECONDS", TEST_POLL_SECONDS)
    monkeypatch.setattr(scratch_server, "SETTLE_SECONDS", TEST_WAIT_SECONDS)
    monkeypatch.setattr(scratch_server, "START_SECONDS", TEST_WAIT_SECONDS)
    return SimpleNamespace(
        dir=server_folder.dir, database_dir=server_folder.database_dir, docker=docker, server=fake_server,
        arguments=["--test-server-dir", str(server_folder.dir)],
    )

################################################################################
### Running the utility
################################################################################

@pytest.fixture
def base_arguments(source_tree) -> list[str]:
    """The command-line options that point every folder to the temporary tree."""
    return [
        "--plex-library-db", str(source_tree["source"] / "com.plexapp.plugins.library.db"),
        "--plex-blobs-db", str(source_tree["source"] / "com.plexapp.plugins.library.blobs.db"),
        "--dir", str(source_tree["dir"]),
        "--library", "lossless",
        "--data-dir", str(source_tree["data"]),
        "--catalog-dir", str(source_tree["catalog"]),
        "--output-dir", str(source_tree["output"]),
        "--log-file", str(source_tree["log"]),
    ]


@pytest.fixture
def run_main(monkeypatch) -> Callable[[list[str]], int]:
    """Return a function that runs plex_tagger.main() with the given options.

    The function returns the exit code (0 when main returns without exiting).
    """

    def run(arguments: list[str]) -> int:
        monkeypatch.setattr(sys, "argv", ["plex_tagger.py"] + arguments)
        # basicConfig does nothing when the root logger has handlers, and pytest
        # adds its own for each test. Remove them so that the log file is made.
        logging.root.handlers = []
        try:
            plex_tagger.main()
        except SystemExit as e:
            return 0 if e.code is None else int(e.code)
        return 0

    return run
