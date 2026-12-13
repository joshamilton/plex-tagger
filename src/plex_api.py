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
from typing import Optional

# Third-party imports
import requests

################################################################################
### Constants
################################################################################

REQUEST_TIMEOUT_SECONDS = 30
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
    """

    def __init__(self, url: str, token: str) -> None:
        """Keep the address of the server and the token.

        Args:
            url: The address of the server, for example http://<nas-address>:<test-port>
            token: The Plex token
        """
        self.url = url.rstrip("/")
        self.token = token

    def request(
        self, method: str, path: str, params: Optional[dict] = None, send_token: bool = True
    ) -> requests.Response:
        """Send one request to the server.

        Args:
            method: The HTTP method, such as GET or PUT
            path: The path on the server, starting with /
            params: The query arguments, or None
            send_token: False to leave the token out of the request

        Returns:
            The response, with a status below 400

        Raises:
            PlexServerError: If the server does not answer or answers with an error
        """
        headers = {"Accept": "application/json"}
        if send_token:
            headers["X-Plex-Token"] = self.token
        logger.debug(f"{method} {path}")
        try:
            response = requests.request(
                method, f"{self.url}{path}", params=params, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS
            )
            response.raise_for_status()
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
