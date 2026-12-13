################################################################################
### test_plex_api.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_api.py, against a local HTTP stub. The token is fake.
################################################################################

import logging

import pytest

from plex_api import PlexClient, PlexServerError, add_token_filter, redact_token

from conftest import FAKE_SERVER_ID, FAKE_TOKEN, FakePlexServer

################################################################################
### Identity check
################################################################################

def test_the_right_identifier_passes(fake_server):
    PlexClient(fake_server.url, FAKE_TOKEN).check_identity(FAKE_SERVER_ID)


def test_a_wrong_identifier_raises_and_shows_both_identifiers(fake_server):
    with pytest.raises(PlexServerError) as error:
        PlexClient(fake_server.url, FAKE_TOKEN).check_identity("another-server-id")
    assert FAKE_SERVER_ID in str(error.value)
    assert "another-server-id" in str(error.value)


def test_a_server_that_does_not_answer_raises(closed_server_url):
    with pytest.raises(PlexServerError):
        PlexClient(closed_server_url, FAKE_TOKEN).check_identity(FAKE_SERVER_ID)


def test_an_answer_without_an_identifier_raises():
    server = FakePlexServer(machine_identifier=None)
    try:
        with pytest.raises(PlexServerError):
            PlexClient(server.url, FAKE_TOKEN).check_identity(FAKE_SERVER_ID)
    finally:
        server.stop()


def test_the_identity_request_does_not_carry_the_token(fake_server):
    PlexClient(fake_server.url, FAKE_TOKEN).check_identity(FAKE_SERVER_ID)
    assert fake_server.requests
    for _, _, headers in fake_server.requests:
        assert "X-Plex-Token" not in headers
        assert FAKE_TOKEN not in str(headers)

################################################################################
### Request helper
################################################################################

def test_a_request_sends_the_token_in_the_header_only(fake_server):
    with pytest.raises(PlexServerError):
        PlexClient(fake_server.url, FAKE_TOKEN).request("GET", "/library/sections")
    method, path, headers = fake_server.requests[-1]
    assert headers["X-Plex-Token"] == FAKE_TOKEN
    assert FAKE_TOKEN not in path


def test_an_error_status_raises_without_the_token(fake_server):
    with pytest.raises(PlexServerError) as error:
        PlexClient(fake_server.url, FAKE_TOKEN).request("GET", "/library/sections")
    assert FAKE_TOKEN not in str(error.value)
    assert "404" in str(error.value)

################################################################################
### Token removal
################################################################################

def test_redact_token():
    assert redact_token(f"failed with {FAKE_TOKEN} in it", FAKE_TOKEN) == "failed with [token removed] in it"
    assert redact_token("no token here", FAKE_TOKEN) == "no token here"
    assert redact_token("text", None) == "text"


def test_the_token_filter_removes_the_token_from_messages_and_tracebacks(tmp_path):
    log_file = tmp_path / "test.log"
    handler = logging.FileHandler(log_file, mode="w")
    handler.setFormatter(logging.Formatter("%(message)s"))
    logging.getLogger().addHandler(handler)
    add_token_filter(FAKE_TOKEN)
    logger = logging.getLogger("token-test")
    logger.setLevel(logging.INFO)
    logger.info(f"message with {FAKE_TOKEN}")
    logger.info("message with %s", FAKE_TOKEN)
    try:
        raise RuntimeError(f"error with {FAKE_TOKEN}")
    except RuntimeError:
        logger.exception("failed")
    handler.close()
    text = log_file.read_text()
    assert FAKE_TOKEN not in text
    assert text.count("[token removed]") == 3
