################################################################################
### conftest.py
### Copyright (c) 2026, Joshua J. Hamilton
### Shared test setup: small fake SQLite databases in a temporary folder, a
### local HTTP stub that answers /identity like a Plex server, and a helper that
### runs the main function of plex_tagger.py. No test uses the NAS or a Plex
### server, and every token in a test is fake.
################################################################################

################################################################################
### Import packages
################################################################################

import json
import logging
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Optional

import pytest

import plex_tagger

################################################################################
### Constants
################################################################################

FAKE_TOKEN = "FAKE-TOKEN-0123456789"
FAKE_SERVER_ID = "fake-server-id-aaaa"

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
        The folders, by key: source, catalog_source, data, catalog, output, log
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
        "data": tmp_path / "work" / "plex_db",
        "catalog": tmp_path / "work" / "catalogs",
        "output": tmp_path / "work" / "report",
        "log": tmp_path / "work" / "plex_tagger.log",
    }

################################################################################
### HTTP stub
################################################################################

class FakePlexServer:
    """A local HTTP server that answers /identity, in a thread.

    Attributes:
        machine_identifier: The identifier the server reports
        requests: The (method, path, headers) of every request received
        url: The address of the server
    """

    def __init__(self, machine_identifier: str = FAKE_SERVER_ID) -> None:
        """Start the server on a free port of the local machine.

        Args:
            machine_identifier: The identifier the server reports
        """
        self.machine_identifier = machine_identifier
        self.requests: list[tuple[str, str, dict]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append(("GET", self.path, dict(self.headers)))
                if self.path == "/identity":
                    body = json.dumps({"MediaContainer": {"machineIdentifier": outer.machine_identifier}}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def log_message(self, format, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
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
### Running the utility
################################################################################

@pytest.fixture
def base_arguments(source_tree) -> list[str]:
    """The command-line options that point every folder to the temporary tree."""
    return [
        "--plex-library-db", str(source_tree["source"] / "com.plexapp.plugins.library.db"),
        "--plex-blobs-db", str(source_tree["source"] / "com.plexapp.plugins.library.blobs.db"),
        "--lossless-catalog", str(source_tree["catalog_source"] / "Lossless" / "catalog.db"),
        "--lossy-catalog", str(source_tree["catalog_source"] / "Lossy" / "catalog.db"),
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
