#!/usr/bin/env python
################################################################################
### plex_sqlite.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Run SQL on the databases of the stopped test server with the SQLite of Plex
### ("Plex SQLite"). It has the collation icu_root and the tokenizer of the
### search index, which a standard SQLite lacks, so a write through it keeps every
### index and the search index of Plex right, and its integrity check tests the
### indexes as Plex reads them. It runs in a throwaway container made from the
### image of the test server, as the user that Plex runs as, with no network and
### with only the folder of the test server mounted. No Plex server runs in it.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import logging
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

# Local imports
from plex_api import PlexServerError
from scratch_server import CONTAINER_NAME, DOCKER_CONTEXT, get_test_host

################################################################################
### Constants
################################################################################

PLEX_SQLITE = "/usr/lib/plexmediaserver/Plex SQLite"
# The folder of the test server (the folder that holds config/) inside the throwaway container.
MOUNT_POINT = "/plex-test"
CONFIG_MOUNT = "/config"
# The longest time of one run of Plex SQLite. The integrity check of a library of 224,000 tracks reads 1.5 GB.
RUN_SECONDS = 3600
INSPECT_SECONDS = 60

logger = logging.getLogger(__name__)

################################################################################
### The throwaway container
################################################################################

@dataclass(frozen=True)
class SqliteRunner:
    """How to run Plex SQLite on the files of the test server.

    Attributes:
        server_dir: The folder of the test server as this program sees it (it holds config/)
        host_dir: The same folder on the NAS (the source of the mounts of the throwaway container)
        image: The image of the test server
        user: The user and group that Plex runs as, for example "1026:100"
    """

    server_dir: Path
    host_dir: str
    image: str
    user: str

    def container_path(self, path: Path) -> str:
        """Give the path of a file of the test server folder inside the throwaway container.

        Args:
            path: A file below server_dir

        Returns:
            The path below MOUNT_POINT

        Raises:
            ValueError: If the file is not below the folder of the test server
        """
        relative = path.resolve().relative_to(self.server_dir.resolve())
        return f"{MOUNT_POINT}/{relative.as_posix()}"


def docker_command(arguments: list[str]) -> list[str]:
    """Give the full Docker command: with the context of the NAS on the Mac, and without it in the container on the NAS.

    Args:
        arguments: The arguments after docker

    Returns:
        The command
    """
    return ["docker"] + arguments if get_test_host() else ["docker", "--context", DOCKER_CONTEXT] + arguments


def inspect_test_server(field_format: str) -> str:
    """Read one value of the container of the test server from docker inspect.

    Args:
        field_format: The Go template of docker inspect --format

    Returns:
        The printed value, without the line end

    Raises:
        PlexServerError: If docker fails
    """
    command = docker_command(["inspect", "--format", field_format, CONTAINER_NAME])
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=INSPECT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PlexServerError(f"{' '.join(command)} could not run: {e}") from None
    if completed.returncode != 0:
        raise PlexServerError(f"{' '.join(command)} failed: {completed.stderr.strip()}")
    return completed.stdout.strip()


def find_runner(server_dir: Path, inspect: Callable[[str], str] = inspect_test_server) -> SqliteRunner:
    """Find the image, the user, and the folder on the NAS of the test server, from Docker.

    The user is PLEX_UID and PLEX_GID of the container, so the throwaway container writes the files as Plex does and
    never as root.

    Args:
        server_dir: The folder of the test server as this program sees it
        inspect: The function that reads a value of the container (tests replace it)

    Returns:
        The runner

    Raises:
        PlexServerError: If a value is missing, or the user is root
    """
    image = inspect("{{.Config.Image}}")
    config_source = inspect(
        "{{range .Mounts}}{{if eq .Destination \"" + CONFIG_MOUNT + "\"}}{{.Source}}{{end}}{{end}}"
    )
    environment = inspect("{{range .Config.Env}}{{println .}}{{end}}").splitlines()
    values = dict(line.split("=", 1) for line in environment if "=" in line)
    uid, gid = values.get("PLEX_UID", ""), values.get("PLEX_GID", "")
    if not image or not config_source:
        raise PlexServerError(f"Docker does not report the image or the /config folder of {CONTAINER_NAME}")
    if not uid.isdigit() or not gid.isdigit() or uid == "0":
        raise PlexServerError(f"{CONTAINER_NAME} has no PLEX_UID and PLEX_GID of a user other than root")
    host_dir = config_source.rstrip("/").rsplit("/", 1)[0]
    return SqliteRunner(server_dir, host_dir, image, f"{uid}:{gid}")


def run_plex_sqlite(
    runner: SqliteRunner, database: Path, sql: str, read_only: bool = False, seconds: float = RUN_SECONDS,
) -> str:
    """Run SQL on one database of the test server with Plex SQLite, and return what it prints.

    The SQL goes to the standard input. The shell stops at the first error (-bail) and exits with a status other
    than 0, which raises here. The test server must be stopped: nothing else may write the files.

    Args:
        runner: How to run it (find_runner)
        database: The database file, below the folder of the test server
        sql: The statements and shell commands
        read_only: True to open the database read-only
        seconds: The longest time of the run

    Returns:
        The standard output

    Raises:
        PlexServerError: If the run fails or takes too long
    """
    arguments = [
        "run", "--rm", "-i", "--network", "none", "--user", runner.user,
        "-v", f"{runner.host_dir}:{MOUNT_POINT}", "--entrypoint", PLEX_SQLITE, runner.image,
        "-bail", *(["-readonly"] if read_only else []), runner.container_path(database),
    ]
    command = docker_command(arguments)
    logger.info(f"Running Plex SQLite on {database.name}{' (read-only)' if read_only else ''}")
    logger.debug(f"Command: {' '.join(command)}")
    started = time.monotonic()
    try:
        completed = subprocess.run(command, input=sql, capture_output=True, text=True, timeout=seconds, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PlexServerError(f"Plex SQLite could not run on {database.name}: {e}") from None
    logger.info(f"Plex SQLite ended in {time.monotonic() - started:.1f} seconds with status {completed.returncode}")
    if completed.returncode != 0:
        raise PlexServerError(
            f"Plex SQLite failed on {database.name} (status {completed.returncode}): "
            f"{(completed.stderr or completed.stdout).strip()[-2000:]}"
        )
    return completed.stdout


def script(statements: list[str], transaction: bool = True) -> str:
    """Join SQL statements into one script for the shell of Plex SQLite.

    Args:
        statements: The statements, without the closing semicolon
        transaction: True to run them in one transaction (BEGIN IMMEDIATE ... COMMIT)

    Returns:
        The text of the script
    """
    lines = [".bail on"]
    if transaction:
        lines.append("BEGIN IMMEDIATE;")
    lines.extend(f"{statement};" for statement in statements)
    if transaction:
        lines.append("COMMIT;")
    return "\n".join(lines) + "\n"


def run_statements(
    runner: SqliteRunner, database: Path, statements: list[str], transaction: bool = True,
    seconds: float = RUN_SECONDS, read_only: bool = False,
) -> list[str]:
    """Run statements in Plex SQLite and give the lines that they print.

    Args:
        runner: How to run it
        database: The database file
        statements: The statements
        transaction: True to run them in one transaction
        seconds: The longest time of the run
        read_only: True to open the database read-only

    Returns:
        The lines of the output (without empty lines)
    """
    output = run_plex_sqlite(runner, database, script(statements, transaction), read_only=read_only, seconds=seconds)
    return [line for line in output.splitlines() if line.strip()]

################################################################################
### Checks
################################################################################

# The full-text tables of Plex. Each has an integrity check of its own (the special insert of FTS4).
FTS_TABLES = ["fts4_metadata_titles_icu", "fts4_tag_titles_icu"]
INTEGRITY_ROWS = 100


def integrity_statements() -> list[str]:
    """Give the statements of the full check of a library database with Plex SQLite.

    The check: PRAGMA integrity_check (every page, row, and index, with the collation of Plex), the check of each
    full-text table, and the links between the search index and its tables: every row of metadata_items has an
    entry, no entry is left without a row, and every tag of a searched type has an entry with its text. The text of a
    title entry is not compared with the row, because the scanner of Plex adds the names of the artist and the album
    to it (docs/plex-schema.md, section 4.11). The output of a database without a
    fault is exactly CLEAN_CHECK_LINES.

    Returns:
        The statements. They change nothing (the check of a full-text table is an INSERT that writes nothing).
    """
    statements = ["SELECT '-- integrity_check'", f"PRAGMA integrity_check({INTEGRITY_ROWS})"]
    for table in FTS_TABLES:
        statements.append(f"INSERT INTO {table}({table}) VALUES('integrity-check')")
        statements.append(f"SELECT 'fts {table}: ok'")
    statements.append(
        "SELECT 'rows without a search entry: ' || COUNT(*) FROM metadata_items m "
        "WHERE NOT EXISTS (SELECT 1 FROM fts4_metadata_titles_icu f WHERE f.docid = m.id)"
    )
    statements.append(
        "SELECT 'fts titles without a row: ' || COUNT(*) FROM fts4_metadata_titles_icu f "
        "WHERE NOT EXISTS (SELECT 1 FROM metadata_items m WHERE m.id = f.docid)"
    )
    statements.append(
        "SELECT 'fts tags missing or different: ' || COUNT(*) FROM tags t LEFT JOIN fts4_tag_titles_icu f ON f.docid = t.id "
        "WHERE t.tag_type IN (0, 1, 2, 4, 6, 207, 400) AND (f.docid IS NULL OR f.tag IS NOT t.tag)"
    )
    return statements


CLEAN_CHECK_LINES = [
    "-- integrity_check", "ok", *[f"fts {table}: ok" for table in FTS_TABLES], "rows without a search entry: 0",
    "fts titles without a row: 0", "fts tags missing or different: 0",
]


def read_check_lines(lines: list[str]) -> list[str]:
    """Find the problems in the output of the check (integrity_statements).

    Args:
        lines: The lines that the check printed

    Returns:
        The problems: every line that a database without a fault does not print, and every line that is missing.
        An empty list means that every part passed.
    """
    problems = [line for line in lines if line not in CLEAN_CHECK_LINES]
    problems.extend(f"missing result: {line}" for line in CLEAN_CHECK_LINES if line not in lines)
    return problems


def check_library_database(runner: SqliteRunner, database: Path, seconds: float = RUN_SECONDS) -> list[str]:
    """Check a library database with Plex SQLite: every index with the collation of Plex, and the search index.

    The check of a full-text table is an INSERT, so the database is opened for writing, and the statements run in a
    transaction that is rolled back.

    Args:
        runner: How to run Plex SQLite
        database: The library database of the stopped test server
        seconds: The longest time of the check

    Returns:
        The problems. An empty list means that every part passed.
    """
    statements = ["BEGIN", *integrity_statements(), "ROLLBACK"]
    lines = run_statements(runner, database, statements, transaction=False, seconds=seconds)
    for line in lines:
        logger.info(f"Plex SQLite check: {line}")
    return read_check_lines(lines)


def check_blobs_database(runner: SqliteRunner, database: Path, seconds: float = RUN_SECONDS) -> list[str]:
    """Check a blobs database with Plex SQLite (PRAGMA integrity_check).

    The database is opened for writing, and the check runs in a transaction that is rolled back. A read-only
    connection to a database in WAL mode cannot remove its -wal and -shm files when it closes (tested), and the run
    writes the finished databases only from a folder that holds the two database files alone.

    Args:
        runner: How to run Plex SQLite
        database: The blobs database of the stopped test server
        seconds: The longest time of the check

    Returns:
        The problems. An empty list means that the check passed.
    """
    lines = run_statements(
        runner, database, ["BEGIN", f"PRAGMA integrity_check({INTEGRITY_ROWS})", "ROLLBACK"], transaction=False,
        seconds=seconds,
    )
    for line in lines:
        logger.info(f"Plex SQLite check: {line}")
    return [] if lines == ["ok"] else lines
