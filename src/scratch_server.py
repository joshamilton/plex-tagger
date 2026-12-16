#!/usr/bin/env python
################################################################################
### scratch_server.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The control of the scratch Plex server (the test server plex-test): stop it,
### put the working copies of the databases into it, start it, wait until it is
### ready, and copy the finished databases out after a clean stop (into the
### library folder, where it touches only those two files and their -wal and -shm
### files). Every Docker
### command goes through run_docker, which allows a few commands only. They run
### with the Docker context of the NAS, or with the local Docker when the
### environment variable PLEX_TEST_HOST is set (in the container on the NAS).
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import contextlib
import logging
import os
import subprocess
import threading
import time
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

# Local imports
from plex_api import PlexClient, PlexServerError, add_token_filter
from plex_tagger_helper import DATABASE_FILES, check_database, copy_and_check, copy_file, show_notice, step_bar

################################################################################
### Constants
################################################################################

# The folder of the test server on the share that the Mac mounts. It is the
# folder that holds config/ (see "Test server" in the README).
DEFAULT_TEST_SERVER_DIR = Path("/Volumes/docker/plex-test")

# Docker settings. They are not options: the utility controls this one container only.
# On the Mac the commands use the Docker context of the NAS. In the container on the NAS Docker is the Docker of
# the NAS and has no context. There the environment variable PLEX_TEST_HOST holds the address of the NAS.
DOCKER_CONTEXT = "synology"
TEST_HOST_VARIABLE = "PLEX_TEST_HOST"
CONTAINER_NAME = "plex-test"
START_TIME_FORMAT = "{{.State.StartedAt}}"
CONTAINER_PORT = "32400/tcp"
STOP_TIMEOUT_SECONDS = 60
PRODUCTION_PORT = 32400

# The two commands that "docker exec" may run in the container: the read of Preferences.xml
# (the view of the file on the Mac can show empty bytes after a restart) and the empty folder
# that a library is pointed to when it is emptied. The folder is lost when the container is
# created again.
PREFERENCES_IN_CONTAINER = "/config/Library/Application Support/Plex Media Server/Preferences.xml"
EMPTY_FOLDER = "/tmp/emptyloc"
# The check of the library database with the SQLite of Plex (it has the collations and the tokenizers of Plex, so
# it finds an index that Plex rejects and a standard SQLite does not). It reads only, and it names the index and the
# row of each fault. The server must be running, because the command runs inside the container.
PLEX_SQLITE = "/usr/lib/plexmediaserver/Plex SQLite"
LIBRARY_DATABASE_IN_CONTAINER = "/config/Library/Application Support/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db"
INTEGRITY_ROWS = 30
INTEGRITY_SECONDS = 7200
# The text that Plex writes to its log for an error of SQLite (for example "SQLITE3:0x208, 779, index corruption").
SQLITE_ERROR_TEXT = b"SQLITE3:"
SQLITE_ERROR_LINES = 6
INTEGRITY_CHECK_ARGUMENTS = [PLEX_SQLITE, "-readonly", LIBRARY_DATABASE_IN_CONTAINER, f"PRAGMA integrity_check({INTEGRITY_ROWS});"]

# The longest time that one Docker command may take, by command.
DOCKER_COMMAND_SECONDS = {"stop": 180, "start": 120}
DOCKER_DEFAULT_SECONDS = 60

# Waits. The listing of the share lags for seconds after a stop or a copy.
SETTLE_SECONDS = 120
START_SECONDS = 900
POLL_SECONDS = 5

# Synology makes folders such as @eaDir (its index) in any folder that it sees. They are not Plex files.
SYNOLOGY_SYSTEM_PREFIX = "@"

# The files that a database leaves beside it: the write-ahead log and the shared memory file.
SIDE_FILE_SUFFIXES = ("-wal", "-shm")

# Where the files are, below the folder of the test server.
SERVER_FOLDER = Path("config") / "Library" / "Application Support" / "Plex Media Server"
PREFERENCES_FILE = "Preferences.xml"
DATABASE_FOLDER = Path("Plug-in Support") / "Databases"
LOG_FOLDER = "Logs"
SERVER_LOG = "Plex Media Server.log"
# Plex writes this text once for each media item that a call marks as deleted (tested, docs/plex-access.md, section 3, item 10).
SOFT_DELETE_TEXT = b"Soft-deleting media item"
ROTATED_LOGS = 5
# The seconds between two reads of the log while the counter watches it. Plex fills the log in about a minute and keeps five rotated files, so the reads must be much shorter than that, whatever --poll-seconds is.
WATCH_SECONDS = 15

logger = logging.getLogger(__name__)

################################################################################
### Docker function
################################################################################

def get_test_host() -> str:
    """Give the address of the NAS from the environment variable PLEX_TEST_HOST.

    Returns:
        The address, or an empty text when the variable is not set or is empty
    """
    return os.environ.get(TEST_HOST_VARIABLE, "").strip()


def run_docker(arguments: list[str]) -> str:
    """Run one Docker command against the NAS and return what it prints.

    The command starts with "docker --context synology". When the environment variable
    PLEX_TEST_HOST is set (in the container on the NAS), it starts with "docker" and has no
    context. It is refused unless it is "stop", "start", or "port" for the container plex-test,
    "inspect" of the start time of that container, "exec" for that container with "cat" of its Preferences.xml, "mkdir -p" of the empty
    folder, or the read-only integrity check of its library database with Plex SQLite, or "context inspect" (which reads the address of the NAS).

    Args:
        arguments: The arguments after "docker --context synology" (or after "docker")

    Returns:
        The standard output of the command

    Raises:
        PlexServerError: If the command is not allowed, cannot run, takes too long, or fails
    """
    allowed = (
        (arguments[:1] in (["stop"], ["start"], ["port"]) and CONTAINER_NAME in arguments)
        or arguments[:2] == ["context", "inspect"]
        or arguments == ["inspect", "--format", START_TIME_FORMAT, CONTAINER_NAME]
        or (
            arguments[:2] == ["exec", CONTAINER_NAME]
            and arguments[2:] in (
                ["cat", PREFERENCES_IN_CONTAINER], ["mkdir", "-p", EMPTY_FOLDER], INTEGRITY_CHECK_ARGUMENTS
            )
        )
    )
    if not allowed:
        raise PlexServerError(f"Refused a Docker command that is not allowed: {' '.join(arguments)}")
    command = ["docker"] + arguments if get_test_host() else ["docker", "--context", DOCKER_CONTEXT] + arguments
    seconds = INTEGRITY_SECONDS if arguments[2:] == INTEGRITY_CHECK_ARGUMENTS else DOCKER_COMMAND_SECONDS.get(arguments[0], DOCKER_DEFAULT_SECONDS)
    logger.info(f"Running: {' '.join(command)}")
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=seconds, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PlexServerError(f"{' '.join(command)} could not run: {e}") from None
    if completed.returncode != 0:
        raise PlexServerError(f"{' '.join(command)} failed: {completed.stderr.strip()}")
    return completed.stdout

################################################################################
### Settings of the test server
################################################################################

@dataclass
class ServerSettings:
    """What the test server holds in Preferences.xml.

    Attributes:
        token: The Plex token of the server (never printed or logged)
        machine_identifier: The identifier that the server must report
    """

    token: str = field(repr=False)
    machine_identifier: str


def parse_server_settings(text: str, source: str) -> ServerSettings:
    """Read the token and the machine identifier from the text of Preferences.xml.

    Args:
        text: The content of Preferences.xml
        source: Where the text came from, for the error messages

    Returns:
        The settings

    Raises:
        ValueError: If the text is not XML or lacks the token or the identifier
    """
    try:
        attributes = ElementTree.fromstring(text).attrib
    except ElementTree.ParseError:
        raise ValueError(f"The preferences file is not valid XML: {source}") from None
    token = attributes.get("PlexOnlineToken")
    machine_identifier = attributes.get("ProcessedMachineIdentifier")
    if not token or not machine_identifier:
        raise ValueError(
            f"{source} has no PlexOnlineToken or ProcessedMachineIdentifier. "
            "Sign the test server in to a Plex account first (see Test server in the README)"
        )
    return ServerSettings(token, machine_identifier)


def read_server_settings(preferences_file: Path) -> ServerSettings:
    """Read the token and the machine identifier from Preferences.xml.

    Args:
        preferences_file: The file Preferences.xml of the test server

    Returns:
        The settings

    Raises:
        FileNotFoundError: If the file does not exist
        ValueError: If the file is not XML or lacks the token or the identifier
    """
    if not preferences_file.is_file():
        raise FileNotFoundError(f"Preferences file not found: {preferences_file}")
    return parse_server_settings(preferences_file.read_text(encoding="utf-8"), str(preferences_file))

################################################################################
### The test server
################################################################################

class SoftDeleteCounter:
    """Count the media items that Plex marks as deleted, from the log of the test server.

    While the call that sets an empty folder runs, the counts of the API do not change, but the log has one line
    "Soft-deleting media item" for each item. The counter starts at the end of the log, so it counts only the lines
    that are written after it was made. Plex renames the log when it reaches 10 MB (about once a minute during the
    soft delete) and keeps five older files, so the counter follows the file that it was reading. A rotated file
    that Plex has already removed is lost, and the count is then a little low.
    """

    def __init__(self, log_dir: Path) -> None:
        """
        Args:
            log_dir: The Logs folder of the test server

        Raises:
            OSError: If the log is not there
        """
        self.log_dir = log_dir
        self.total = 0
        self.lock = threading.Lock()
        self.identity, self.position = self.stat_of(self.log_path(0)), self.log_path(0).stat().st_size

    def log_path(self, number: int) -> Path:
        """The current log (0) or the rotated file with the number 1 to ROTATED_LOGS."""
        return self.log_dir / (SERVER_LOG if number == 0 else SERVER_LOG.replace(".log", f".{number}.log"))

    @staticmethod
    def stat_of(path: Path) -> tuple[int, int]:
        """The identity of a file: its device and its inode, which stay the same when Plex renames it."""
        status = path.stat()
        return status.st_dev, status.st_ino

    def read_from(self, path: Path, position: int) -> tuple[int, int]:
        """Count the lines in a file from a position, up to its last complete line.

        Returns:
            The number of lines and the position after the last complete line
        """
        with open(path, "rb") as handle:
            handle.seek(position)
            data = handle.read()
        end = data.rfind(b"\n") + 1
        return data[:end].count(SOFT_DELETE_TEXT), position + end

    def update(self) -> int:
        """Read the new lines of the log.

        Returns:
            The number of items that were marked since the counter was made

        Raises:
            OSError: If the log cannot be read
        """
        with self.lock:
            return self.read_new()

    @contextlib.contextmanager
    def watch(self, seconds: float = WATCH_SECONDS):
        """Read the log every few seconds in a thread, so that no rotated file is lost between two polls of the run.

        Inside the block, update() gives the count of the last read. A read that fails is tried again at the next time.

        Args:
            seconds: The seconds between two reads
        """
        stop = threading.Event()

        def loop() -> None:
            while not stop.wait(seconds):
                try:
                    self.update()
                except OSError as e:
                    logger.warning(f"The log of the test server cannot be read ({e}); the count of the soft delete waits")

        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        try:
            yield self
        finally:
            stop.set()
            thread.join()

    def read_new(self) -> int:
        """Read the new lines of the log (update() calls it with the lock)."""
        current = self.log_path(0)
        identity, size = self.stat_of(current), current.stat().st_size
        if identity == self.identity and size >= self.position:
            found, self.position = self.read_from(current, self.position)
            self.total += found
            return self.total
        # The log was rotated: finish the old file (now a rotated file), then read every newer rotated file and the new log.
        old_number = next(
            (number for number in range(1, ROTATED_LOGS + 1)
             if self.log_path(number).exists() and self.stat_of(self.log_path(number)) == self.identity),
            1 if identity == self.identity else None,
        )
        if old_number is None and size >= self.position:
            # No rotated file is the old file, and the log has not shrunk: the identity reads differently on this share
            # (a network share can give a new inode number at each call), so go on with the same file.
            found, self.position = self.read_from(current, self.position)
            self.total += found
            return self.total
        if old_number is not None:
            found, _ = self.read_from(self.log_path(old_number), self.position)
            self.total += found
            for number in range(old_number - 1, 0, -1):
                found, _ = self.read_from(self.log_path(number), 0)
                self.total += found
        found, self.position = self.read_from(current, 0)
        self.total += found
        self.identity = identity
        return self.total


class ScratchServer:
    """The test server plex-test, controlled through Docker and the mounted share.

    Attributes:
        token: The Plex token of the server, for the log filter (never print it)
        client: The Plex client, set when the server is ready
    """

    def __init__(
        self,
        server_dir: Path,
        docker_runner: Optional[Callable[[list[str]], str]] = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        lock_fields: bool = True,
    ) -> None:
        """Find the files of the test server and read its settings.

        Nothing is stopped, started, or copied here.

        Args:
            server_dir: The folder of the test server on the share (it holds config/)
            docker_runner: The function that runs a Docker command (default: run_docker; tests replace it)
            sleep: The function that waits (tests replace it)
            clock: The function that gives the time in seconds (tests replace it)
            lock_fields: The choice about locks that each client of this server gets (see PlexClient)

        Raises:
            FileNotFoundError: If the folder, the preferences file, or the databases folder is missing
            ValueError: If the preferences file lacks the token or the identifier
        """
        self.server_dir = server_dir
        self.run_docker = docker_runner if docker_runner is not None else run_docker
        self.sleep = sleep
        self.clock = clock
        self.lock_fields = lock_fields
        self.settle_seconds = SETTLE_SECONDS
        self.start_seconds = START_SECONDS
        self.poll_seconds = POLL_SECONDS
        self.client: Optional[PlexClient] = None

        server_folder = server_dir / SERVER_FOLDER
        self.database_dir = server_folder / DATABASE_FOLDER
        self.log_dir = server_folder / LOG_FOLDER
        if not self.database_dir.is_dir():
            raise FileNotFoundError(f"The databases folder of the test server is not found: {self.database_dir}")
        self.settings = read_server_settings(server_folder / PREFERENCES_FILE)
        self.token = self.settings.token

    ############################################################################
    ### Address
    ############################################################################

    def find_address(self) -> str:
        """Build the address of the test server from Docker.

        The host is the host of the Docker context (the NAS), or the value of the
        environment variable PLEX_TEST_HOST when it is set (then no context is read).
        The port is the one that Docker reports for the container. Port 32400 is
        production and is refused.

        Returns:
            The address, for example http://<nas-address>:<test-port>

        Raises:
            PlexServerError: If the host or the port is not found, or the port is production
        """
        host = get_test_host()
        if not host:
            host_text = self.run_docker(
                ["context", "inspect", DOCKER_CONTEXT, "--format", "{{.Endpoints.docker.Host}}"]
            ).strip()
            host = urlparse(host_text).hostname
        if not host:
            raise PlexServerError("The Docker context has no host address")
        port_lines = self.run_docker(["port", CONTAINER_NAME, CONTAINER_PORT]).strip().splitlines()
        port_text = port_lines[0].rsplit(":", 1)[-1].strip() if port_lines else ""
        if not port_text.isdigit():
            raise PlexServerError(f"Docker does not report a port for {CONTAINER_NAME}")
        port = int(port_text)
        if port == PRODUCTION_PORT:
            raise PlexServerError(f"Port {PRODUCTION_PORT} is the production server. It is never used")
        return f"http://{host}:{port}"

    ############################################################################
    ### Waiting
    ############################################################################

    def wait_until(
        self, condition: Callable[[], bool], seconds: float, what: str, progress: Optional[Callable[[int], None]] = None
    ) -> None:
        """Poll until a condition holds.

        Args:
            condition: A function that returns True when the wait is over
            seconds: The longest time to wait
            what: What is waited for, for the error message
            progress: A function that is called with 0 at each poll, so that the bar of a step with no known
                length shows the time used (default: none)

        Raises:
            PlexServerError: If the condition does not hold in time
        """
        deadline = self.clock() + seconds
        while not condition():
            if self.clock() >= deadline:
                raise PlexServerError(f"Waited {seconds:g} seconds for {what}")
            if progress is not None:
                progress(0)
            self.sleep(self.poll_seconds)

    ############################################################################
    ### Stop, load, start
    ############################################################################

    def leftover_names(self) -> list[str]:
        """List the files in the databases folder that are not one of the two database files.

        The folders that Synology makes for its own index (@eaDir, @tmp) are not counted. They are not from Plex.

        Returns:
            The sorted names, for example the -wal and -shm files that a killed server leaves
        """
        names = {path.name for path in self.database_dir.iterdir() if not path.name.startswith(SYNOLOGY_SYSTEM_PREFIX)}
        return sorted(names - set(DATABASE_FILES.values()))

    def folder_is_clean(self) -> bool:
        """Say whether the databases folder holds exactly the two database files.

        Returns:
            True after a clean stop
        """
        names = {path.name for path in self.database_dir.iterdir() if not path.name.startswith(SYNOLOGY_SYSTEM_PREFIX)}
        return names == set(DATABASE_FILES.values())

    def stop(self, require_clean: bool = True) -> None:
        """Stop the server and, by default, wait until only the two database files are left.

        This is one numbered step. Its bar shows the time used.

        A server that does not end within the stop time of Docker is killed, and a killed server leaves -wal and
        -shm files that never go away (seen on a library of 224,226 tracks, while a request ran for 20 minutes).
        Use require_clean=False where the databases of the server are not used afterward: after a failed step, and
        at the start of a run (load_databases removes the files and replaces both databases).

        Args:
            require_clean: True to wait for a clean folder and fail when it does not come. False to look once, log
                a warning that names the leftover files, and go on.

        Raises:
            PlexServerError: If Docker fails, or (with require_clean) other files such as -wal remain
        """
        with step_bar("Stopping the test server") as bar:
            if not self.stop_container(require_clean, bar.update):
                return
        logger.info("The test server is stopped, and its databases are complete")

    def stop_container(self, require_clean: bool, progress: Optional[Callable[[int], None]] = None) -> bool:
        """Stop the container and check its databases folder (the work of stop, without a numbered step).

        Args:
            require_clean: See stop
            progress: A function that is called with 0 at each poll (default: none)

        Returns:
            True when the folder holds only the two database files. False after a warning (only without require_clean).

        Raises:
            PlexServerError: If Docker fails, or (with require_clean) other files such as -wal remain
        """
        self.run_docker(["stop", "-t", str(STOP_TIMEOUT_SECONDS), CONTAINER_NAME])
        if require_clean:
            try:
                self.wait_until(
                    self.folder_is_clean, self.settle_seconds,
                    f"a clean stop (only the two database files in {self.database_dir})", progress=progress,
                )
            except PlexServerError as e:
                leftovers = ", ".join(self.leftover_names()) or "none (a database file is missing)"
                raise PlexServerError(
                    f"{e}. These other files are there: {leftovers}. A server that Docker kills leaves -wal and -shm files"
                ) from None
        elif not self.folder_is_clean():
            leftovers = ", ".join(self.leftover_names()) or "none (a database file is missing)"
            logger.warning(
                f"The test server is stopped, but its databases are not complete. These other files are in "
                f"{self.database_dir}: {leftovers}. The next run removes them when it loads the databases"
            )
            return False
        return True

    def load_databases(self, sources: dict[str, Path]) -> None:
        """Replace the databases of the stopped server with the working copies.

        Old -wal and -shm files are removed first. Each copy goes to a temporary
        name and is renamed when complete. Each size must equal the source size.
        Each file is one numbered step.

        Args:
            sources: The working copy of each database to load, by label ("library", "blobs").
                A database that is not named stays as it is.

        Raises:
            PlexServerError: If a copied file does not have the size of its source
        """
        for name in DATABASE_FILES.values():
            for suffix in SIDE_FILE_SUFFIXES:
                (self.database_dir / (name + suffix)).unlink(missing_ok=True)
        for label, source in sources.items():
            name = DATABASE_FILES[label]
            dest = self.database_dir / name
            try:
                copy_file(source, dest, description=f"Loading {name}")
            except BaseException:
                dest.with_name(dest.name + ".part").unlink(missing_ok=True)
                raise
            self.wait_until(
                lambda: dest.stat().st_size == source.stat().st_size, self.settle_seconds,
                f"{dest.name} to have the size of its source",
            )
        logger.info(f"The working copies are in {self.database_dir}")

    def start_and_wait(self) -> None:
        """Start the server and wait until it answers /identity with its own identifier.

        The address is read after the start, because Docker reports no port for a stopped container.
        A starting server answers 503 until its start-up maintenance is done. That
        is not an error. When the server answers, the identifier must be the one in
        Preferences.xml, or the run stops. Then the client is built.

        This is one numbered step. Its bar shows the time used.

        Raises:
            PlexServerError: If the server does not become ready in time, or is another server
        """
        with step_bar("Starting the test server") as bar:
            self.start_container(bar.update)

    def start_container(self, progress: Optional[Callable[[int], None]] = None) -> None:
        """Start the container, wait for its answer, and build the client (the work of start_and_wait, without a numbered step).

        Args:
            progress: A function that is called with 0 at each poll (default: none)

        Raises:
            PlexServerError: If the server does not become ready in time, or is another server
        """
        # A stopped container publishes no port, so the address is read after the start.
        # Nothing is sent to the server before the port is checked.
        self.run_docker(["start", CONTAINER_NAME])
        url = self.find_address()
        # The file on the share can show empty bytes after a restart, so read it in the container.
        settings = parse_server_settings(
            self.run_docker(["exec", CONTAINER_NAME, "cat", PREFERENCES_IN_CONTAINER]),
            f"{CONTAINER_NAME}:{PREFERENCES_IN_CONTAINER}",
        )
        if settings.token != self.token:
            add_token_filter(settings.token)
        self.settings = settings
        self.token = settings.token
        # The counts are read from the database file only in the container on the NAS, where the file is on a disk
        # of the same machine. A file that is read through a network share is not safe for a database in WAL mode.
        database_file = self.database_dir / DATABASE_FILES["library"] if get_test_host() else None
        client = PlexClient(
            url, self.token, lock_fields=self.lock_fields, database_file=database_file, error_reader=self.sqlite_error_lines
        )

        def is_ready() -> bool:
            try:
                client.get_machine_identifier()
            except PlexServerError:
                return False
            return True

        self.wait_until(is_ready, self.start_seconds, f"{url} to answer /identity", progress=progress)
        client.check_identity(self.settings.machine_identifier)
        self.client = client

    def restart(self) -> None:
        """Stop the server, wait for a clean stop, and start it again, with no numbered step.

        The scan step uses it between rounds, so that the memory of the server and of its scanner starts again.
        The client of the server is replaced (self.client).

        Raises:
            PlexServerError: If the stop is not clean, or the server does not become ready
        """
        show_notice("Restarting the test server", logger)
        self.stop_container(require_clean=True)
        self.start_container()

    def started_at(self) -> str:
        """Read the time at which the container started the last time (Docker, State.StartedAt).

        Returns:
            The time as Docker writes it. It changes at every start, so a changed value means that someone
            stopped or recreated the server.
        """
        return self.run_docker(["inspect", "--format", START_TIME_FORMAT, CONTAINER_NAME]).strip()

    ############################################################################
    ### Empty folder, and the library database out of the stopped server
    ############################################################################

    def sqlite_error_lines(self) -> list[str]:
        """Read the last errors of SQLite from the log of the test server (newest last).

        Returns:
            At most SQLITE_ERROR_LINES lines of the log that hold an error of SQLite, from the current log and the
            rotated logs (an empty list when there are none or the logs cannot be read)
        """
        lines: list[str] = []
        for number in range(0, ROTATED_LOGS + 1):
            path = self.log_dir / (SERVER_LOG if number == 0 else SERVER_LOG.replace(".log", f".{number}.log"))
            try:
                data = path.read_bytes()
            except OSError:
                continue
            found = [line.decode("utf-8", errors="replace") for line in data.splitlines() if SQLITE_ERROR_TEXT in line]
            lines = found[-SQLITE_ERROR_LINES:]
            if lines:
                break
        return lines

    def check_library_database(self) -> list[str]:
        """Check the library database of the running test server with the SQLite of Plex, and name each fault.

        The check reads only. A fault is a line such as "row 1452480 missing from index index_name" or
        "wrong # of entries in index index_name". The check takes several minutes on a large library.

        Returns:
            The lines of the check, at most INTEGRITY_ROWS faults ("ok" alone when the database has none)

        Raises:
            PlexServerError: If the command cannot run
        """
        output = self.run_docker(["exec", CONTAINER_NAME] + INTEGRITY_CHECK_ARGUMENTS)
        return [line for line in output.splitlines() if line.strip()]

    def make_empty_folder(self) -> str:
        """Make the empty folder in the container that a library is pointed to when it is emptied.

        Returns:
            The path of the folder in the container
        """
        self.run_docker(["exec", CONTAINER_NAME, "mkdir", "-p", EMPTY_FOLDER])
        return EMPTY_FOLDER

    def soft_delete_counter(self) -> Optional[SoftDeleteCounter]:
        """Make the counter of the items that Plex marks as deleted, or None when the log cannot be read.

        Returns:
            The counter, which starts at the end of the log now
        """
        try:
            return SoftDeleteCounter(self.log_dir)
        except OSError as e:
            logger.warning(f"The log of the test server cannot be read ({e}), so the progress of the soft delete is not shown")
            return None

    def fetch_database(self, label: str, dest: Path) -> None:
        """Copy one database out of the stopped server, for the SQL step.

        Call it only after a clean stop. The copy is one numbered step.

        Args:
            label: "library" or "blobs"
            dest: The file to write

        Raises:
            PlexServerError: If the server folder is not clean
        """
        if not self.folder_is_clean():
            raise PlexServerError("The test server is not stopped cleanly, so its database is not copied")
        source = self.database_dir / DATABASE_FILES[label]
        copy_file(source, dest, description=f"Fetching {source.name}")
        if dest.stat().st_size != source.stat().st_size:
            raise PlexServerError(f"The copy {dest} does not have the size of {source}")

    ############################################################################
    ### Finished databases
    ############################################################################

    def write_finished_databases(self, finished_dir: Path) -> None:
        """Copy the two database files from the stopped server and check them.

        Call it only after a clean stop. A copy that fails its check is deleted. The folder can be a library
        folder with other files: only the two database files and their -wal and -shm files are touched.

        Args:
            finished_dir: The folder for the finished databases

        Raises:
            PlexServerError: If the server folder is not clean
            ValueError: If a copy fails its check
        """
        if not self.folder_is_clean():
            raise PlexServerError("The test server is not stopped cleanly, so no finished databases are written")
        # A -wal file of an older database must not sit beside the new file.
        remove_finished_databases(finished_dir)
        for name in DATABASE_FILES.values():
            copy_and_check(self.database_dir / name, finished_dir / name, check_database)
        logger.info(f"The finished databases are in {finished_dir}")


def remove_finished_databases(finished_dir: Path) -> None:
    """Delete the finished databases of an earlier run, so that no old file is mistaken for a new one.

    The folder is the library folder, which holds the catalog, the music, and other files. Only the two
    database files and their -wal and -shm files are removed.

    Args:
        finished_dir: The folder for the finished databases
    """
    for name in DATABASE_FILES.values():
        for suffix in ("",) + SIDE_FILE_SUFFIXES:
            (finished_dir / (name + suffix)).unlink(missing_ok=True)
