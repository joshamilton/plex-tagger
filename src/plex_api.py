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
from typing import Callable, Optional, Union

# Third-party imports
import requests

################################################################################
### Constants
################################################################################

REQUEST_TIMEOUT_SECONDS = 30
# A count request has to wait for the database work of a scan, so it gets more time (see docs/plex-access.md, section 3, item 10)
COUNT_TIMEOUT_SECONDS = 180

# The number of items in one fill call or one read of items by id.
BATCH_SIZE = 100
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
    header. The calls that a rule needs are added in the session of that rule.

    A call that sets or clears a field locks it ("and lock it" in the calls below). With lock_fields
    False the same call unlocks the field instead (lock_entry).
    """

    def __init__(self, url: str, token: str, lock_fields: bool = True) -> None:
        """Keep the address of the server, the token, and the choice about locks.

        Args:
            url: The address of the server, for example http://<nas-address>:<test-port>
            token: The Plex token
            lock_fields: True to lock every field that a call sets or clears. False to send the unlock
                (locked=0) in its place, so that no call leaves a field locked.
        """
        self.url = url.rstrip("/")
        self.token = token
        self.lock_fields = lock_fields

    def lock_entry(self, name: str) -> dict:
        """The query argument that locks a field, or unlocks it when locks are off.

        Args:
            name: The name of the field, as the lock list of Plex names it

        Returns:
            For example {"title.locked": 1}, or {"title.locked": 0} when locks are off
        """
        return {f"{name}.locked": 1 if self.lock_fields else 0}

    def request(
        self,
        method: str,
        path: str,
        params: Optional[dict] = None,
        send_token: bool = True,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        ignore_timeout: bool = False,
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

    def merge_items(self, survivor: int, others: list[int]) -> None:
        """Merge items into one. The item in the path survives (tested on a test server).

        The albums and tracks of the other items move to the survivor, and the
        other items are deleted. Only artists of one section are tested.

        Args:
            survivor: The row id of the item that stays
            others: The row ids of the items that are merged into it

        Raises:
            PlexServerError: If the server does not answer or answers with an error
        """
        ids = ",".join(str(other) for other in others)
        self.request("PUT", f"/library/metadata/{survivor}/merge?ids={ids}")
        logger.info(f"Merged items {ids} into item {survivor}")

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
        section = self.find_section(section_id, COUNT_TIMEOUT_SECONDS)
        if section is None:
            raise PlexServerError(f"The test server has no library {section_id}", 404)
        return bool(section.get("refreshing"))

    def count_items(self, section_id: int, item_type: int) -> int:
        """Count the artists (8), albums (9), or tracks (10) of a library.

        Args:
            section_id: The Plex section id
            item_type: 8, 9, or 10

        Returns:
            The number of items
        """
        container = self.get_container(
            f"/library/sections/{section_id}/all",
            {"type": item_type, "X-Plex-Container-Start": 0, "X-Plex-Container-Size": 0},
            timeout=COUNT_TIMEOUT_SECONDS,
        )
        return int(container.get("totalSize", 0))

    def count_analyzed_tracks(self, section_id: int) -> int:
        """Count the tracks of a library that Plex has analyzed (tested, docs/plex-access.md, section 3, item 14).

        A track gets its duration (and its audio codec) when Plex analyzes the file. The filter on the duration
        counts the tracks that have one, whatever their codec. The request does not list the tracks.

        Args:
            section_id: The Plex section id

        Returns:
            The number of tracks that are analyzed
        """
        container = self.get_container(
            f"/library/sections/{section_id}/all",
            {"type": 10, "duration>>": 0, "X-Plex-Container-Start": 0, "X-Plex-Container-Size": 0},
            timeout=COUNT_TIMEOUT_SECONDS,
        )
        return int(container.get("totalSize", 0))

    def list_items(self, section_id: int, item_type: int) -> list[dict]:
        """List every item of one type in a library, page by page.

        The list shows at most two genres of an item. Read the genres with get_items.

        Args:
            section_id: The Plex section id
            item_type: 8, 9, or 10

        Returns:
            The items as dicts with the keys of the Plex answer
        """
        items: list[dict] = []
        while True:
            container = self.get_container(
                f"/library/sections/{section_id}/all",
                {"type": item_type, "X-Plex-Container-Start": len(items), "X-Plex-Container-Size": PAGE_SIZE},
                timeout=120,
            )
            page = list(container.get("Metadata", []))
            items.extend(page)
            if not page or len(items) >= int(container.get("totalSize", 0)):
                return items

    def get_items(self, row_ids: list[int], progress: Optional[Callable[[int], None]] = None) -> list[dict]:
        """Read items by row id, with all their genres.

        Args:
            row_ids: The Plex row ids
            progress: A function that is called with the number of row ids of each batch after the batch is read
                (a batch that the server answers with 404 counts too). Default: none.

        Returns:
            The items, in no fixed order. A row id that the server does not have is left out.
        """
        items: list[dict] = []
        for start in range(0, len(row_ids), READ_BATCH_SIZE):
            batch = row_ids[start:start + READ_BATCH_SIZE]
            ids = ",".join(str(row_id) for row_id in batch)
            try:
                items.extend(self.get_container(f"/library/metadata/{ids}", timeout=120).get("Metadata", []))
            except PlexServerError as e:
                if e.status_code != 404:
                    raise
            if progress is not None:
                progress(len(batch))
        return items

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
            timeout=timeout,
        )
        logger.info(f"Library {section_id}: the folders are now {len(folders)} folder(s)")

    def scan_section(self, section_id: int) -> None:
        """Start a forced scan of a library.

        Args:
            section_id: The Plex section id
        """
        self.request("GET", f"/library/sections/{section_id}/refresh", {"force": 1})

    def empty_trash(self, section_id: int) -> None:
        """Remove the items of missing files. The call runs past the timeout, so poll the counts afterward (tested).

        Args:
            section_id: The Plex section id
        """
        self.request("PUT", f"/library/sections/{section_id}/emptyTrash", ignore_timeout=True)

    def create_music_section(self, name: str, folders: list[str]) -> int:
        """Create a music library, as in the test of the test server (tested). It scans at once.

        The two settings that the call can set are set afterward.

        Args:
            name: The name of the new library
            folders: The absolute folders of the library

        Returns:
            The section id that Plex gave to the library

        Raises:
            PlexServerError: If the call fails or the new library is not in the list
        """
        before = {int(section["key"]) for section in self.list_sections()}
        self.request(
            "POST", "/library/sections",
            {
                "name": name, "type": "artist", "agent": "com.plexapp.agents.none",
                "scanner": "Plex Music Scanner", "language": "xn", "location": folders,
            },
        )
        new_ids = [int(section["key"]) for section in self.list_sections() if int(section["key"]) not in before]
        if len(new_ids) != 1:
            raise PlexServerError(f"After the creation of {name!r} the server shows {len(new_ids)} new libraries")
        self.request("PUT", f"/library/sections/{new_ids[0]}/prefs", {"albumSort": 1})
        self.request("PUT", f"/library/sections/{new_ids[0]}/prefs", {"augmentWithSharedContent": "false"})
        return new_ids[0]

    def delete_section(self, section_id: int) -> None:
        """Delete a library. The server answers late and does not answer other calls meanwhile (tested).

        Args:
            section_id: The Plex section id
        """
        self.request("DELETE", f"/library/sections/{section_id}", ignore_timeout=True)

    ############################################################################
    ### Fill calls (tested: docs/plex-access.md, section 3)
    ############################################################################

    def edit_items(self, section_id: int, item_type: int, row_ids: list[int], fields: dict) -> None:
        """Set fields of items of one type in one call.

        Args:
            section_id: The Plex section id
            item_type: 8, 9, or 10
            row_ids: The row ids, at most BATCH_SIZE
            fields: The query arguments that name the fields, for example {"titleSort.value": "x"}
        """
        params: dict[str, Union[str, int, list]] = {"type": item_type, "id": ",".join(str(row_id) for row_id in row_ids)}
        params.update(fields)
        self.request("PUT", f"/library/sections/{section_id}/all", params)

    def set_date(self, section_id: int, item_type: int, row_ids: list[int], date_text: str) -> None:
        """Set the date and lock it. The year follows the date. A track locks only the date, an album the date and the year.

        Args:
            section_id: The Plex section id
            item_type: 9 or 10
            row_ids: The row ids
            date_text: The date as YYYY-MM-DD
        """
        self.edit_items(
            section_id, item_type, row_ids,
            {"originallyAvailableAt.value": date_text, **self.lock_entry("originallyAvailableAt")},
        )

    def set_genres(self, section_id: int, item_type: int, row_ids: list[int], genres: list[str]) -> None:
        """Add genres in the given order and lock them. A genre that is already there is not duplicated.

        Args:
            section_id: The Plex section id
            item_type: 8 or 9
            row_ids: The row ids
            genres: The genre names, in order
        """
        fields: dict = {f"genre[{number}].tag.tag": genre for number, genre in enumerate(genres)}
        fields.update(self.lock_entry("genre"))
        self.edit_items(section_id, item_type, row_ids, fields)

    def remove_tag(self, section_id: int, item_type: int, row_ids: list[int], field: str, name: str) -> None:
        """Remove one tag from items, and lock the field. One call removes one name only (tested).

        Args:
            section_id: The Plex section id
            item_type: 8, 9, or 10
            row_ids: The row ids
            field: The tag field: genre, collection, country, label, mood, style, format, subformat, or similar
            name: The name of the tag, as Plex shows it
        """
        self.edit_items(section_id, item_type, row_ids, {f"{field}[].tag.tag-": name, **self.lock_entry(field)})

    def remove_genre(self, section_id: int, item_type: int, row_ids: list[int], genre: str) -> None:
        """Remove one genre from items.

        Args:
            section_id: The Plex section id
            item_type: 8, 9, or 10
            row_ids: The row ids
            genre: The genre name
        """
        self.remove_tag(section_id, item_type, row_ids, "genre", genre)

    def clear_value(self, section_id: int, item_type: int, row_ids: list[int], field: str) -> None:
        """Make a field empty and lock it, so that a later scan does not fill it again (tested).

        This clears the text and number fields (summary, studio, tagline, contentRating, audienceRating,
        and rating) and the pictures (thumb, art, banner, theme, clearLogo, and squareArt).

        Args:
            section_id: The Plex section id
            item_type: 8, 9, or 10
            row_ids: The row ids
            field: The name of the field
        """
        self.edit_items(section_id, item_type, row_ids, {f"{field}.value": "", **self.lock_entry(field)})

    def set_track_artist(self, section_id: int, row_ids: list[int], artist: str) -> None:
        """Set the track artist (the field originalTitle) of tracks and lock it.

        Args:
            section_id: The Plex section id
            row_ids: The row ids
            artist: The text for all the tracks, or an empty text to clear it
        """
        self.edit_items(
            section_id, TRACK_TYPE, row_ids, {"originalTitle.value": artist, **self.lock_entry("originalTitle")}
        )

    def set_disc(self, section_id: int, row_ids: list[int], disc: Optional[int]) -> None:
        """Set the disc number of tracks and lock it (tested, docs/plex-access.md, section 3, item 8).

        Args:
            section_id: The Plex section id
            row_ids: The row ids
            disc: The disc number, or None to clear it (an empty value with the lock)
        """
        self.edit_items(
            section_id, TRACK_TYPE, row_ids,
            {"absoluteIndex.value": "" if disc is None else disc, **self.lock_entry("absoluteIndex")},
        )

    def set_track_number(self, section_id: int, row_ids: list[int], number: int) -> None:
        """Set the track number of tracks and lock it.

        Args:
            section_id: The Plex section id
            row_ids: The row ids
            number: The track number
        """
        self.edit_items(section_id, TRACK_TYPE, row_ids, {"index.value": number, **self.lock_entry("index")})

    def set_track_title(self, section_id: int, row_ids: list[int], title: str) -> None:
        """Set the title of tracks and lock it.

        Args:
            section_id: The Plex section id
            row_ids: The row ids
            title: The title for all the tracks
        """
        self.edit_items(section_id, TRACK_TYPE, row_ids, {"title.value": title, **self.lock_entry("title")})

    def set_item_title(self, row_id: int, title: str) -> None:
        """Rename one album or one artist and lock the title. The call merges nothing (tested).

        Args:
            row_id: The row id of the album or the artist
            title: The new title or name

        Raises:
            PlexServerError: If the server does not answer or answers with an error
        """
        self.request("PUT", f"/library/metadata/{row_id}", {"title.value": title, **self.lock_entry("title")})

    def set_sort_title(self, section_id: int, item_type: int, row_id: int, text: str) -> None:
        """Set the sort title of one item and lock it.

        Args:
            section_id: The Plex section id
            item_type: 8, 9, or 10
            row_id: The row id
            text: The sort title
        """
        self.edit_items(section_id, item_type, [row_id], {"titleSort.value": text, **self.lock_entry("titleSort")})
