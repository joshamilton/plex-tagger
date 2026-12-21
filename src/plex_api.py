#!/usr/bin/env python
################################################################################
### plex_api.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The client of the Plex HTTP API: the request helper, the identity check of
### the server, and the removal of the token from text and from the log.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import logging
import sqlite3
import time
from pathlib import Path
from typing import Callable, Iterator, Optional

# Third-party imports
import requests

# Local imports
from plex_tagger_helper import compare_icu_root

################################################################################
### Constants
################################################################################

REQUEST_TIMEOUT_SECONDS = 30
# A count request of the API is heavy for Plex, and Plex does not cancel it when the client stops waiting. The next
# count then waits behind the one that was given up (see docs/plex-access.md, section 3, item 10). So the client waits
# a long time for the answer. The counts of a run on the NAS do not use this call (see PlexClient.database_file).
COUNT_TIMEOUT_SECONDS = 1800
# The call that says whether a library scans is cheap and answers in milliseconds, so a silent server shows soon.
REFRESHING_TIMEOUT_SECONDS = 180
# The seconds that a read of the database file waits for a lock.
DATABASE_COUNT_TIMEOUT_SECONDS = 60
# After a scan Plex analyzes its whole library database (the log says "Database analyze"). The analysis locks the
# database for writes, and a call that writes fails with status 500 ("database is locked") after about 100 seconds. The
# analysis took 1.4 minutes on a small library and 4.5 minutes on a library of 36,598 tracks, and it takes longer as
# the library grows. A call that can be repeated without harm is sent again for this many seconds.
BUSY_RETRY_SECONDS = 1800
# The seconds between two tries of such a call.
BUSY_PAUSE_SECONDS = 30
# The statuses of a database that is busy.
BUSY_STATUSES = (500, 503)
# A line of the Plex log that has one of these texts says that the database is damaged. A call that fails for this reason
# fails again at every try, so it is not sent again.
DAMAGE_TEXTS = ("malformed", "corrupt")

sleep = time.sleep
clock = time.monotonic

READ_BATCH_SIZE = 50

# The number of items in one page of a list of a section.
PAGE_SIZE = 1000

# The Plex type number of an artist, an album, and a track.
ARTIST_TYPE = 8
ALBUM_TYPE = 9
TRACK_TYPE = 10
REDACTED = "[token removed]"

logger = logging.getLogger(__name__)

################################################################################
### Token functions
################################################################################

def redact_token(text: str, token: Optional[str]) -> str:
    """Replace the token in a text.

    Args:
        text: Any text, such as an error message
        token: The Plex token, or None

    Returns:
        The text, with every copy of the token replaced
    """
    if token:
        return text.replace(token, REDACTED)
    return text


class TokenFilter(logging.Filter):
    """A log filter that removes the token from every record, even the traceback."""

    def __init__(self, token: str) -> None:
        """Keep the token that the filter removes.

        Args:
            token: The Plex token
        """
        super().__init__()
        self.token = token

    def filter(self, record: logging.LogRecord) -> bool:
        """Remove the token from the message and the traceback of a record.

        Args:
            record: The log record

        Returns:
            Always True, so the record is kept
        """
        record.msg = redact_token(record.getMessage(), self.token)
        record.args = None
        if record.exc_info:
            # Write the traceback as text now, so that the token can be removed.
            record.exc_text = redact_token(logging.Formatter().formatException(record.exc_info), self.token)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact_token(record.exc_text, self.token)
        return True


def add_token_filter(token: Optional[str]) -> None:
    """Add the token filter to every handler of the root logger.

    Call it after the logging is set up.

    Args:
        token: The Plex token, or None (nothing is added)
    """
    if not token:
        return
    for handler in logging.getLogger().handlers:
        handler.addFilter(TokenFilter(token))

################################################################################
### Plex client
################################################################################

class PlexServerError(RuntimeError):
    """The server does not answer, answers with an error, or is the wrong server.

    Attributes:
        status_code: The HTTP status of the answer, or None when there was none
    """

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        """Keep the message and the HTTP status.

        Args:
            message: What went wrong
            status_code: The HTTP status of the answer, or None
        """
        super().__init__(message)
        self.status_code = status_code


class PlexClient:
    """A client of one Plex server.

    The token goes only in the request header, and the client never logs a
    header. A run uses the client to scan, to read the library, and to search.
    It writes no value through the API: the repair writes with the SQLite of Plex.
    """

    def __init__(
        self, url: str, token: str, database_file: Optional[Path] = None,
        error_reader: Optional[Callable[[], list[str]]] = None,
    ) -> None:
        """Keep the address of the server and the token.

        Args:
            url: The address of the server, for example http://<nas-address>:<test-port>
            token: The Plex token
            database_file: The library database of the server, on a disk of this machine, or None. With a file
                the counts (count_items) are read from the file and not from the API,
                because the API counts are heavy for Plex. A file that is read through a network share is not
                safe for a database in WAL mode, so a run on another machine passes None. After one failed read
                the client sets this to None and uses the API.
            error_reader: A function that gives the last lines of the Plex log that hold an error of SQLite, or None.
                A call that is sent again after a busy answer (retry_busy) reads the lines after each failure. A new
                line that says the database is damaged ends the retries at once (see DAMAGE_TEXTS).
        """
        self.url = url.rstrip("/")
        self.error_reader = error_reader
        self.token = token
        self.database_file = database_file

    def request(
        self,
        method: str,
        path: str,
        params: Optional[dict] = None,
        send_token: bool = True,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        ignore_timeout: bool = False,
        retry_busy: bool = False,
    ) -> Optional[requests.Response]:
        """Send one request to the server.

        Args:
            method: The HTTP method, such as GET or PUT
            path: The path on the server, starting with /
            params: The query arguments, or None. A list value repeats the argument.
            send_token: False to leave the token out of the request
            timeout: The seconds to wait for the answer
            ignore_timeout: True for a call that keeps running on the server after the
                timeout (emptyTrash): the call then returns None instead of an error
            retry_busy: True for a call that can be repeated without harm (it sets a value, it adds nothing). When
                the server answers with a status of BUSY_STATUSES (the database is locked while Plex analyzes it),
                the call is sent again after BUSY_PAUSE_SECONDS, for at most BUSY_RETRY_SECONDS.

        Returns:
            The response, with a status below 400, or None after an ignored timeout

        Raises:
            PlexServerError: If the server does not answer or answers with an error
        """
        started = clock()
        earlier_lines: Optional[set[str]] = None
        while True:
            try:
                return self.send_request(method, path, params, send_token, timeout, ignore_timeout)
            except PlexServerError as e:
                if not retry_busy or e.status_code not in BUSY_STATUSES or clock() - started >= BUSY_RETRY_SECONDS:
                    raise
                damage, earlier_lines = self.find_new_damage(earlier_lines)
                if damage:
                    raise PlexServerError(
                        f"{e}; the call is not sent again, because Plex says that its database is damaged: {damage}",
                        e.status_code,
                    ) from None
                logger.warning(
                    f"{method} {path}: the server is busy ({e}); the call is sent again in {BUSY_PAUSE_SECONDS} "
                    f"seconds ({clock() - started:.0f} seconds since the first try)"
                )
                sleep(BUSY_PAUSE_SECONDS)

    def find_new_damage(self, earlier_lines: Optional[set[str]]) -> tuple[Optional[str], Optional[set[str]]]:
        """Find out whether a failed call fails because the database of Plex is damaged.

        A locked database writes no such line, and an old line of damage stays in every later read, so only a line that
        was not there at the failure before counts: the call has failed twice for the reason in the line. The first failure
        therefore only takes the lines. A log that cannot be read says nothing.

        Args:
            earlier_lines: The lines at the failure before, or None at the first failure

        Returns:
            The newest new line that says the database is damaged (None when there is none), and the lines that were read
            (None when there is no reader or it failed)
        """
        if self.error_reader is None:
            return None, None
        try:
            lines = set(self.error_reader())
        except (OSError, PlexServerError):
            return None, earlier_lines
        if earlier_lines is None:
            return None, lines
        new = sorted(line for line in lines - earlier_lines if any(text in line.lower() for text in DAMAGE_TEXTS))
        return (new[-1] if new else None), lines

    def send_request(
        self, method: str, path: str, params: Optional[dict], send_token: bool, timeout: float, ignore_timeout: bool,
    ) -> Optional[requests.Response]:
        """Send one request once (the arguments are those of request).

        Returns:
            The response, with a status below 400, or None after an ignored timeout

        Raises:
            PlexServerError: If the server does not answer or answers with an error
        """
        headers = {"Accept": "application/json"}
        if send_token:
            headers["X-Plex-Token"] = self.token
        logger.debug(f"{method} {path}")
        try:
            response = requests.request(
                method, f"{self.url}{path}", params=params, headers=headers, timeout=timeout
            )
            response.raise_for_status()
        except requests.ReadTimeout:
            if ignore_timeout:
                logger.info(f"{method} {path}: no answer in {timeout:g} seconds, the call keeps running on the server")
                return None
            raise PlexServerError(f"{method} {path} failed: no answer in {timeout:g} seconds", None) from None
        except requests.RequestException as e:
            # The token is only in the header, but remove it from the text anyway.
            status_code = e.response.status_code if e.response is not None else None
            raise PlexServerError(
                redact_token(f"{method} {path} failed: {e}", self.token), status_code
            ) from None
        return response

    def get_machine_identifier(self) -> str:
        """Read the machine identifier of the server from /identity.

        The request has no token: the server answers /identity without one, and
        a server that may be the wrong one must not receive the token.

        Returns:
            The machine identifier

        Raises:
            PlexServerError: If the server does not answer or the answer has no identifier
        """
        response = self.request("GET", "/identity", send_token=False)
        try:
            identifier = response.json()["MediaContainer"]["machineIdentifier"]
        except (ValueError, KeyError, TypeError):
            identifier = None
        if not isinstance(identifier, str) or not identifier:
            raise PlexServerError("The answer of /identity has no machineIdentifier")
        return identifier

    def check_identity(self, expected_id: str) -> None:
        """Stop unless the server is the one that was named.

        Args:
            expected_id: The machine identifier that the server must report

        Raises:
            PlexServerError: If the server does not answer or reports another identifier
        """
        found_id = self.get_machine_identifier()
        if found_id != expected_id:
            raise PlexServerError(
                f"Wrong server: it reports the identifier {found_id}, and {expected_id} was expected"
            )
        logger.info(f"Identity check passed: {self.url} is server {found_id}")

    def get_item(self, rating_key: int) -> Optional[dict]:
        """Read one item (an artist, album, or track) by its Plex row id.

        Args:
            rating_key: The Plex row id

        Returns:
            The item as a dict with the keys of the Plex answer ("title", "type", and so on)
            and the key "librarySectionID", or None if the server has no such item

        Raises:
            PlexServerError: If the server does not answer, or answers with an error other than 404
        """
        try:
            response = self.request("GET", f"/library/metadata/{rating_key}")
        except PlexServerError as e:
            if e.status_code == 404:
                return None
            raise
        try:
            container = response.json()["MediaContainer"]
            item = dict(container["Metadata"][0])
        except (ValueError, KeyError, IndexError, TypeError):
            raise PlexServerError(f"The answer for item {rating_key} has no item") from None
        item.setdefault("librarySectionID", container.get("librarySectionID"))
        return item


    ############################################################################
    ### Reads
    ############################################################################

    def get_container(self, path: str, params: Optional[dict] = None, timeout: float = REQUEST_TIMEOUT_SECONDS) -> dict:
        """Read the MediaContainer of an answer.

        Args:
            path: The path on the server
            params: The query arguments, or None
            timeout: The seconds to wait for the answer

        Returns:
            The MediaContainer as a dict

        Raises:
            PlexServerError: If the server does not answer, answers with an error, or the answer has no container
        """
        response = self.request("GET", path, params, timeout=timeout)
        try:
            return dict(response.json()["MediaContainer"])
        except (ValueError, KeyError, TypeError):
            raise PlexServerError(f"The answer of {path} has no MediaContainer") from None

    def list_sections(self, timeout: float = REQUEST_TIMEOUT_SECONDS) -> list[dict]:
        """List the libraries of the server.

        Args:
            timeout: The seconds to wait for the answer

        Returns:
            One dict for each library, with the keys of the Plex answer ("key", "title", "type",
            "agent", "language", "refreshing", and "Location")
        """
        return list(self.get_container("/library/sections", timeout=timeout).get("Directory", []))

    def find_section(self, section_id: int, timeout: float = REQUEST_TIMEOUT_SECONDS) -> Optional[dict]:
        """Find one library of the server.

        Args:
            section_id: The Plex section id
            timeout: The seconds to wait for the answer

        Returns:
            The library as in list_sections, or None when the server has no such library
        """
        for section in self.list_sections(timeout):
            if int(section["key"]) == section_id:
                return section
        return None

    def section_is_refreshing(self, section_id: int) -> bool:
        """Say whether a library is scanning (the field refreshing of the library, tested).

        Args:
            section_id: The Plex section id

        Returns:
            True while the library scans

        Raises:
            PlexServerError: If the library is not on the server
        """
        section = self.find_section(section_id, REFRESHING_TIMEOUT_SECONDS)
        if section is None:
            raise PlexServerError(f"The test server has no library {section_id}", 404)
        return bool(section.get("refreshing"))

    def read_count_from_database(self, query: str, parameters: tuple) -> list[tuple]:
        """Run one counting query on the library database of the server, read-only, and close the connection.

        Nothing stays open, so nothing is held back for Plex. The file is not opened as immutable, because it
        changes while the server runs. A stand-in for the collation icu_root is registered, because an index of
        metadata_items uses it.

        Args:
            query: The SQL text
            parameters: The values of the query

        Returns:
            The rows of the answer

        Raises:
            sqlite3.Error: If the file cannot be read
            OSError: If the file cannot be reached
        """
        connection = sqlite3.connect(
            f"{self.database_file.resolve().as_uri()}?mode=ro", uri=True, timeout=DATABASE_COUNT_TIMEOUT_SECONDS
        )
        try:
            connection.create_collation("icu_root", compare_icu_root)
            return connection.execute(query, parameters).fetchall()
        finally:
            connection.close()

    def stop_reading_database(self, error: Exception) -> None:
        """Log that a read of the database file failed, and use the API for the counts from now on."""
        logger.warning(f"The count from the database file failed ({error}); the counts of the API are used from now on")
        self.database_file = None

    def count_items(self, section_id: int, item_type: int) -> int:
        """Count the artists (8), albums (9), or tracks (10) of a library.

        With a database file the count is a read of the file (0.04 s on a library of 224,344 tracks, where the
        API took up to 336 s while Plex was busy). Both give the same number (tested).

        Args:
            section_id: The Plex section id
            item_type: 8, 9, or 10

        Returns:
            The number of items
        """
        if self.database_file is not None:
            try:
                rows = self.read_count_from_database(
                    "SELECT count(*) FROM metadata_items WHERE library_section_id = ? AND metadata_type = ?",
                    (section_id, item_type),
                )
                return int(rows[0][0])
            except (sqlite3.Error, OSError) as e:
                self.stop_reading_database(e)
        container = self.get_container(
            f"/library/sections/{section_id}/all",
            {"type": item_type, "X-Plex-Container-Start": 0, "X-Plex-Container-Size": 0},
            timeout=COUNT_TIMEOUT_SECONDS,
        )
        return int(container.get("totalSize", 0))


    def read_batch_by_id(self, row_ids: list[int]) -> list[dict]:
        """Read one batch of items by row id, with all their genres.

        Args:
            row_ids: The Plex row ids of one batch (at most READ_BATCH_SIZE)

        Returns:
            The items. Empty when the server answers 404 (none of the row ids exists).
        """
        ids = ",".join(str(row_id) for row_id in row_ids)
        try:
            return list(self.get_container(f"/library/metadata/{ids}", timeout=120).get("Metadata", []))
        except PlexServerError as e:
            if e.status_code != 404:
                raise
            return []

    def iter_item_answers(
        self, section_id: int, item_type: int, progress: Optional[Callable[[int], None]] = None
    ) -> Iterator[dict]:
        """Read every item of one type in a library, one page at a time, and give the answers one by one.

        A page of the list (PAGE_SIZE items) gives the row ids. The row ids are read by id in batches of
        READ_BATCH_SIZE, because the list shows at most two genres of an item and no lock list. Only one page
        is in memory at any time, so the caller can keep what it needs from each answer and drop the rest.

        Args:
            section_id: The Plex section id
            item_type: 8, 9, or 10
            progress: A function that is called with the number of row ids of each batch after the batch is read
                (a batch that the server answers with 404 counts too). Default: none.

        Yields:
            The items as dicts with the keys of the Plex answer, in no fixed order. A row id that the server
            does not have is left out.
        """
        start = 0
        while True:
            container = self.get_container(
                f"/library/sections/{section_id}/all",
                {"type": item_type, "X-Plex-Container-Start": start, "X-Plex-Container-Size": PAGE_SIZE},
                timeout=120,
            )
            row_ids = [int(item["ratingKey"]) for item in container.get("Metadata", [])]
            total = int(container.get("totalSize", 0))
            # Drop the answers of the list: only the row ids are kept while the page is read by id.
            del container
            for first in range(0, len(row_ids), READ_BATCH_SIZE):
                batch = row_ids[first:first + READ_BATCH_SIZE]
                yield from self.read_batch_by_id(batch)
                if progress is not None:
                    progress(len(batch))
            start += len(row_ids)
            if not row_ids or start >= total:
                return

    ############################################################################
    ### Libraries
    ############################################################################

    def set_section_folders(self, section_id: int, folders: list[str], timeout: float = REQUEST_TIMEOUT_SECONDS) -> None:
        """Replace the folders of a library. The library scans (tested).

        The call needs the agent and the language of the library, so they are read first. Plex does
        part of the work inside the call: on a library of 224,226 tracks, setting an empty folder
        marked about 190 items per second as deleted before it answered (about 20 minutes in all).

        Args:
            section_id: The Plex section id
            folders: The absolute folders of the library
            timeout: The seconds to wait for the answer of the call (default: the timeout of any call)

        Raises:
            PlexServerError: If the library is not on the server (status 404) or the call fails
        """
        section = self.find_section(section_id)
        if section is None:
            raise PlexServerError(f"The test server has no library {section_id}", 404)
        self.request(
            "PUT", f"/library/sections/{section_id}",
            {"agent": section["agent"], "language": section["language"], "location": folders},
            timeout=timeout, retry_busy=True,
        )
        logger.info(f"Library {section_id}: the folders are now {len(folders)} folder(s)")

    def scan_section(self, section_id: int) -> None:
        """Start a forced scan of a library.

        Args:
            section_id: The Plex section id
        """
        self.request("GET", f"/library/sections/{section_id}/refresh", {"force": 1}, retry_busy=True)

    def scan_folder(self, section_id: int, folder: str) -> None:
        """Start a forced scan of one folder of a library (tested, docs/plex-access.md, section 3, item 9).

        Args:
            section_id: The Plex section id
            folder: The absolute folder in the container. It must be a folder of the library or below one.
        """
        self.request("GET", f"/library/sections/{section_id}/refresh", {"path": folder, "force": 1}, retry_busy=True)

    def empty_trash(self, section_id: int) -> None:
        """Remove the items of missing files. The call runs past the timeout, so poll the counts afterward (tested).

        Args:
            section_id: The Plex section id
        """
        self.request("PUT", f"/library/sections/{section_id}/emptyTrash", ignore_timeout=True)
