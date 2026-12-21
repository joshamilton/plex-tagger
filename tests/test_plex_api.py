################################################################################
### test_plex_api.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_api.py, against a local HTTP stub. The token is fake.
################################################################################

import logging
import sqlite3

import pytest

from urllib.parse import parse_qs, urlparse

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
### Reads
################################################################################

SECTIONS = {"MediaContainer": {"Directory": [
    {"key": "8", "title": "Lossy", "agent": "com.plexapp.agents.none", "language": "xn", "refreshing": False,
     "Location": [{"id": 1, "path": "/a"}]},
    {"key": "10", "title": "Lossless", "agent": "com.plexapp.agents.none", "language": "xn", "refreshing": True,
     "Location": [{"id": 2, "path": "/b"}]},
]}}


def query_of(server, method, prefix):
    """The query arguments of the last request that starts with a path."""
    for sent_method, path, _ in reversed(server.requests):
        if sent_method == method and path.startswith(prefix):
            return parse_qs(urlparse(path).query, keep_blank_values=True)
    raise AssertionError(f"no {method} {prefix}")


def test_the_sections_are_listed_and_found_by_id(fake_server):
    fake_server.canned[("GET", "/library/sections")] = (200, SECTIONS)
    client = PlexClient(fake_server.url, FAKE_TOKEN)
    assert [section["title"] for section in client.list_sections()] == ["Lossy", "Lossless"]
    assert client.find_section(10)["title"] == "Lossless"
    assert client.find_section(99) is None


def test_refreshing_is_read_from_the_library_and_a_missing_library_raises(fake_server):
    fake_server.canned[("GET", "/library/sections")] = (200, SECTIONS)
    client = PlexClient(fake_server.url, FAKE_TOKEN)
    assert client.section_is_refreshing(10) is True
    assert client.section_is_refreshing(8) is False
    with pytest.raises(PlexServerError, match="no library 99"):
        client.section_is_refreshing(99)


def test_the_count_is_the_total_size_of_an_empty_page_of_the_type(fake_server):
    fake_server.canned[("GET", "/library/sections/10/all")] = (200, {"MediaContainer": {"size": 0, "totalSize": 15975}})
    assert PlexClient(fake_server.url, FAKE_TOKEN).count_items(10, 10) == 15975
    assert query_of(fake_server, "GET", "/library/sections/10/all") == {
        "type": ["10"], "X-Plex-Container-Start": ["0"], "X-Plex-Container-Size": ["0"],
    }


def test_the_answers_are_read_page_by_page_and_by_id_in_batches_and_a_missing_id_is_left_out(fake_server, monkeypatch):
    import plex_api
    monkeypatch.setattr(plex_api, "PAGE_SIZE", 3)
    monkeypatch.setattr(plex_api, "READ_BATCH_SIZE", 2)
    pages = {0: ["1", "2", "3"], 3: ["4", "5"]}
    client = PlexClient(fake_server.url, FAKE_TOKEN)
    calls = []

    def get_container(path, params=None, timeout=30):
        calls.append((path, params["X-Plex-Container-Start"] if params else None))
        if path.endswith("/3"):
            raise PlexServerError("gone", 404)
        if path.startswith("/library/sections"):
            return {"totalSize": 5, "Metadata": [{"ratingKey": key} for key in pages[params["X-Plex-Container-Start"]]]}
        return {"Metadata": [{"ratingKey": part} for part in path.rsplit("/", 1)[1].split(",")]}

    client.get_container = get_container
    ticks = []
    items = list(client.iter_item_answers(10, 10, progress=ticks.append))
    assert [item["ratingKey"] for item in items] == ["1", "2", "4", "5"]
    assert [call[0] for call in calls] == [
        "/library/sections/10/all", "/library/metadata/1,2", "/library/metadata/3",
        "/library/sections/10/all", "/library/metadata/4,5",
    ]
    assert [call[1] for call in calls if call[1] is not None] == [0, 3]
    assert ticks == [2, 1, 2]


def test_a_page_is_read_by_id_before_the_next_page_is_listed(fake_server, monkeypatch):
    import plex_api
    monkeypatch.setattr(plex_api, "PAGE_SIZE", 2)
    client = PlexClient(fake_server.url, FAKE_TOKEN)
    order = []

    def get_container(path, params=None, timeout=30):
        order.append("list" if path.startswith("/library/sections") else "read")
        if path.startswith("/library/sections"):
            start = params["X-Plex-Container-Start"]
            return {"totalSize": 4, "Metadata": [{"ratingKey": str(start + 1)}, {"ratingKey": str(start + 2)}]}
        return {"Metadata": [{"ratingKey": part} for part in path.rsplit("/", 1)[1].split(",")]}

    client.get_container = get_container
    answers = client.iter_item_answers(10, 10)
    next(answers)
    assert order == ["list", "read"]
    assert len(list(answers)) == 3
    assert order == ["list", "read", "list", "read"]


def test_a_type_without_items_gives_no_answer(fake_server):
    client = PlexClient(fake_server.url, FAKE_TOKEN)
    client.get_container = lambda path, params=None, timeout=30: {"totalSize": 0}
    assert list(client.iter_item_answers(10, 8)) == []


################################################################################
### Libraries
################################################################################

def test_the_folders_of_a_library_are_replaced_with_its_agent_and_language(fake_server):
    fake_server.canned[("GET", "/library/sections")] = (200, SECTIONS)
    fake_server.canned[("PUT", "/library/sections/10")] = (200, None)
    PlexClient(fake_server.url, FAKE_TOKEN).set_section_folders(10, ["/tmp/emptyloc", "/b/c"])
    assert query_of(fake_server, "PUT", "/library/sections/10") == {
        "agent": ["com.plexapp.agents.none"], "language": ["xn"], "location": ["/tmp/emptyloc", "/b/c"],
    }


def test_the_folders_of_a_library_that_is_not_there_are_not_set(fake_server):
    fake_server.canned[("GET", "/library/sections")] = (200, SECTIONS)
    with pytest.raises(PlexServerError, match="no library 99"):
        PlexClient(fake_server.url, FAKE_TOKEN).set_section_folders(99, ["/x"])
    assert not [r for r in fake_server.requests if r[0] == "PUT"]


def test_the_call_that_sets_the_folders_waits_longer_when_it_is_asked_to(fake_server):
    import time
    fake_server.canned[("GET", "/library/sections")] = (200, SECTIONS)
    fake_server.canned[("PUT", "/library/sections/10")] = (200, None)
    handler_class = fake_server.server.RequestHandlerClass
    old = handler_class.do_PUT

    def slow(self):
        time.sleep(0.6)
        old(self)

    handler_class.do_PUT = slow
    try:
        client = PlexClient(fake_server.url, FAKE_TOKEN)
        with pytest.raises(PlexServerError, match="no answer in 0.2 seconds"):
            client.set_section_folders(10, ["/x"], timeout=0.2)
        client.set_section_folders(10, ["/x"], timeout=5)
    finally:
        handler_class.do_PUT = old


def test_a_library_that_is_not_there_answers_with_status_404(fake_server):
    fake_server.canned[("GET", "/library/sections")] = (200, SECTIONS)
    with pytest.raises(PlexServerError) as caught:
        PlexClient(fake_server.url, FAKE_TOKEN).set_section_folders(99, ["/x"])
    assert caught.value.status_code == 404


def test_the_counts_and_the_refreshing_check_wait_longer_than_other_calls(fake_server, monkeypatch):
    import plex_api
    seen = []
    original = plex_api.requests.request

    def spy(method, url, **keywords):
        seen.append((url.rsplit("/", 1)[-1], keywords["timeout"]))
        return original(method, url, **keywords)

    monkeypatch.setattr(plex_api.requests, "request", spy)
    fake_server.canned[("GET", "/library/sections")] = (200, SECTIONS)
    fake_server.canned[("GET", "/library/sections/10/all")] = (200, {"MediaContainer": {"totalSize": 5}})
    client = PlexClient(fake_server.url, FAKE_TOKEN)
    client.count_items(10, 10)
    client.section_is_refreshing(10)
    client.list_sections()
    assert seen == [("all", 1800), ("sections", 180), ("sections", 30)]



def test_a_refreshing_check_of_a_library_that_is_not_there_answers_with_status_404(fake_server):
    fake_server.canned[("GET", "/library/sections")] = (200, SECTIONS)
    with pytest.raises(PlexServerError) as caught:
        PlexClient(fake_server.url, FAKE_TOKEN).section_is_refreshing(99)
    assert caught.value.status_code == 404


def test_a_forced_scan_is_requested(fake_server):
    fake_server.canned[("GET", "/library/sections/10/refresh")] = (200, None)
    PlexClient(fake_server.url, FAKE_TOKEN).scan_section(10)
    assert query_of(fake_server, "GET", "/library/sections/10/refresh") == {"force": ["1"]}


def test_a_call_that_is_slow_returns_none_when_the_timeout_is_ignored_and_raises_otherwise(fake_server):
    import time
    handler_class = fake_server.server.RequestHandlerClass
    old = handler_class.do_PUT

    def slow(self):
        time.sleep(0.6)
        old(self)

    handler_class.do_PUT = slow
    try:
        client = PlexClient(fake_server.url, FAKE_TOKEN)
        assert client.request("PUT", "/library/sections/10/emptyTrash", timeout=0.2, ignore_timeout=True) is None
        with pytest.raises(PlexServerError, match="no answer in 0.2 seconds"):
            client.request("PUT", "/library/sections/10/emptyTrash", timeout=0.2)
    finally:
        handler_class.do_PUT = old


def test_empty_trash_sends_a_put_and_ignores_a_late_answer(fake_server):
    fake_server.canned[("PUT", "/library/sections/10/emptyTrash")] = (200, None)
    PlexClient(fake_server.url, FAKE_TOKEN).empty_trash(10)
    assert fake_server.requests[-1][:2] == ("PUT", "/library/sections/10/emptyTrash")



################################################################################
### The token in the path
################################################################################


def test_the_token_is_not_in_the_path_of_any_call(fake_server):
    fake_server.canned[("GET", "/library/sections/10/refresh")] = (200, None)
    PlexClient(fake_server.url, FAKE_TOKEN).scan_folder(10, "/volume1/TheLibrary/Audio/Lossless/A")
    assert fake_server.requests
    assert all(FAKE_TOKEN not in path for _, path, _ in fake_server.requests)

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



################################################################################
### Counts from the database file
################################################################################

def make_plex_database(path):
    """A small library database in WAL mode, as Plex keeps it: items of three types in two sections, and media items."""
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE metadata_items (id integer primary key, library_section_id integer, metadata_type integer)")
    connection.execute("CREATE TABLE media_items (id integer primary key, library_section_id integer, metadata_item_id integer, duration integer)")
    rows = [(1, 10, 8), (2, 10, 9), (3, 10, 9), (4, 10, 10), (5, 10, 10), (6, 10, 10), (7, 20, 10)]
    connection.executemany("INSERT INTO metadata_items VALUES (?, ?, ?)", rows)
    connection.executemany(
        "INSERT INTO media_items VALUES (?, ?, ?, ?)",
        [(1, 10, 4, 1000), (2, 10, 4, 1000), (3, 10, 5, None), (4, 10, 6, 7), (5, 20, 7, 5)],
    )
    connection.commit()
    connection.close()
    return path


def test_the_counts_are_read_from_the_database_file_and_not_from_the_api(tmp_path):
    database = make_plex_database(tmp_path / "library.db")
    client = PlexClient("http://127.0.0.1:1", FAKE_TOKEN, database_file=database)
    assert [client.count_items(10, item_type) for item_type in (8, 9, 10)] == [1, 2, 3]
    assert client.count_items(20, 10) == 1
    assert client.database_file == database


def test_the_counts_are_read_while_another_connection_has_a_write_open(tmp_path):
    database = make_plex_database(tmp_path / "library.db")
    writer = sqlite3.connect(database, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO metadata_items VALUES (99, 10, 10)")
    try:
        client = PlexClient("http://127.0.0.1:1", FAKE_TOKEN, database_file=database)
        assert client.count_items(10, 10) == 3
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_a_read_of_the_file_does_not_change_the_database_and_leaves_no_connection_open(tmp_path):
    database = make_plex_database(tmp_path / "library.db")
    before = database.read_bytes()
    client = PlexClient("http://127.0.0.1:1", FAKE_TOKEN, database_file=database)
    client.count_items(10, 10)
    assert database.read_bytes() == before
    # A connection that is still open would keep the file in use, and a writer could not truncate the log.
    writer = sqlite3.connect(database, isolation_level=None)
    writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    writer.close()


def test_the_database_path_may_hold_spaces_and_a_hash(tmp_path):
    folder = tmp_path / "Plex Media Server #1"
    folder.mkdir()
    client = PlexClient("http://127.0.0.1:1", FAKE_TOKEN, database_file=make_plex_database(folder / "library.db"))
    assert client.count_items(10, 8) == 1


def test_a_count_without_a_database_file_is_the_count_of_the_api(fake_server):
    fake_server.canned[("GET", "/library/sections/10/all")] = (200, {"MediaContainer": {"size": 0, "totalSize": 7}})
    client = PlexClient(fake_server.url, FAKE_TOKEN, database_file=None)
    assert client.count_items(10, 10) == 7


def test_after_a_failed_read_of_the_file_the_api_gives_the_counts_from_then_on(fake_server, tmp_path, caplog):
    fake_server.canned[("GET", "/library/sections/10/all")] = (200, {"MediaContainer": {"size": 0, "totalSize": 7}})
    broken = tmp_path / "library.db"
    broken.write_bytes(b"this is not a database" * 50)
    client = PlexClient(fake_server.url, FAKE_TOKEN, database_file=broken)
    with caplog.at_level(logging.WARNING):
        assert client.count_items(10, 10) == 7
        assert client.count_items(10, 9) == 7
    assert client.database_file is None
    assert caplog.text.count("the counts of the API are used from now on") == 1


def test_a_missing_database_file_falls_back_to_the_api(fake_server, tmp_path):
    fake_server.canned[("GET", "/library/sections/10/all")] = (200, {"MediaContainer": {"size": 0, "totalSize": 9}})
    client = PlexClient(fake_server.url, FAKE_TOKEN, database_file=tmp_path / "gone.db")
    assert client.count_items(10, 10) == 9
    assert client.database_file is None


def test_the_token_is_not_in_the_log_when_the_read_of_the_file_fails(fake_server, tmp_path, caplog):
    fake_server.canned[("GET", "/library/sections/10/all")] = (200, {"MediaContainer": {"totalSize": 1}})
    client = PlexClient(fake_server.url, FAKE_TOKEN, database_file=tmp_path / "gone.db")
    with caplog.at_level(logging.DEBUG):
        client.count_items(10, 10)
    assert FAKE_TOKEN not in caplog.text


################################################################################
### A busy database (Plex analyzes it after a scan and the database is locked)
################################################################################

def busy_client(monkeypatch, answers):
    """A client whose requests give the answers in order (an error is raised, anything else is returned), with a fake clock."""
    import plex_api
    now = {"seconds": 0.0}
    sleeps = []
    sent = []

    def fake_send(self, method, path, params, send_token, timeout, ignore_timeout):
        sent.append((method, path))
        answer = answers[min(len(sent), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def fake_sleep(seconds):
        sleeps.append(seconds)
        now["seconds"] += seconds

    monkeypatch.setattr(plex_api.PlexClient, "send_request", fake_send)
    monkeypatch.setattr(plex_api, "sleep", fake_sleep)
    monkeypatch.setattr(plex_api, "clock", lambda: now["seconds"])
    return PlexClient("http://x", FAKE_TOKEN), sent, sleeps


def test_a_call_that_can_be_repeated_is_sent_again_after_a_500(monkeypatch, caplog):
    client, sent, sleeps = busy_client(monkeypatch, [PlexServerError("PUT /a failed: 500", 500)] * 3 + ["done"])
    with caplog.at_level(logging.WARNING, logger="plex_api"):
        assert client.request("PUT", "/a", retry_busy=True) == "done"
    assert len(sent) == 4
    assert sleeps == [30, 30, 30]
    assert "the server is busy" in caplog.text
    assert FAKE_TOKEN not in caplog.text


def test_a_call_that_can_be_repeated_stops_after_the_retry_time(monkeypatch):
    import plex_api
    client, sent, sleeps = busy_client(monkeypatch, [PlexServerError("PUT /a failed: 500", 500)])
    with pytest.raises(PlexServerError, match="500"):
        client.request("PUT", "/a", retry_busy=True)
    assert sum(sleeps) >= plex_api.BUSY_RETRY_SECONDS
    assert len(sent) == plex_api.BUSY_RETRY_SECONDS // plex_api.BUSY_PAUSE_SECONDS + 1


def test_a_call_without_retry_fails_at_once(monkeypatch):
    client, sent, sleeps = busy_client(monkeypatch, [PlexServerError("PUT /a failed: 500", 500)])
    with pytest.raises(PlexServerError):
        client.request("PUT", "/a")
    assert len(sent) == 1 and sleeps == []


@pytest.mark.parametrize("status", [400, 404, None])
def test_an_error_that_is_not_a_busy_database_is_not_repeated(monkeypatch, status):
    client, sent, sleeps = busy_client(monkeypatch, [PlexServerError("failed", status)])
    with pytest.raises(PlexServerError):
        client.request("PUT", "/a", retry_busy=True)
    assert len(sent) == 1 and sleeps == []


def test_the_folders_of_a_library_are_set_again_after_a_500(monkeypatch):
    client, sent, sleeps = busy_client(monkeypatch, [{"agent": "x"}])
    monkeypatch.setattr(client, "find_section", lambda section_id: {"agent": "a", "language": "l"})
    results = [PlexServerError("PUT failed", 500), "done"]
    calls = []

    def fake_send(self, method, path, params, send_token, timeout, ignore_timeout):
        calls.append((method, path))
        answer = results[len(calls) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(type(client), "send_request", fake_send)
    client.set_section_folders(10, ["/a"])
    assert calls == [("PUT", "/library/sections/10")] * 2
    assert sleeps == [30]


def test_the_calls_that_add_something_are_not_repeated(monkeypatch):
    client, sent, sleeps = busy_client(monkeypatch, [PlexServerError("failed", 500)])
    with pytest.raises(PlexServerError):
        client.empty_trash(10)
    assert len(sent) == 1 and sleeps == []


################################################################################
### A damaged database is not a busy database
################################################################################

def reader_of(*reads):
    """An error reader that gives the lists in order, and the last list again and again."""
    calls = []

    def read():
        calls.append(1)
        item = reads[min(len(calls), len(reads)) - 1]
        if isinstance(item, Exception):
            raise item
        return item

    return read


CORRUPT_1 = "Dec 20, 2026 15:09:59.739 [1] ERROR - [Req#56e0] SQLITE3:0x208, 779, index corruption at line 103270"
CORRUPT_2 = "Dec 20, 2026 15:10:29.741 [1] ERROR - [Req#56e1] SQLITE3:0x208, 779, index corruption at line 103270"
LOCKED_1 = "Dec 20, 2026 15:09:59.739 [1] ERROR - [Req#56e0] SQLITE3:0x5, 5, database is locked"
LOCKED_2 = "Dec 20, 2026 15:10:29.741 [1] ERROR - [Req#56e1] SQLITE3:0x5, 5, database is locked"


def test_a_call_that_fails_twice_with_a_new_line_of_damage_is_not_sent_again(monkeypatch):
    client, sent, sleeps = busy_client(monkeypatch, [PlexServerError("PUT /a failed: 500", 500)])
    client.error_reader = reader_of([CORRUPT_1], [CORRUPT_1, CORRUPT_2])
    with pytest.raises(PlexServerError) as error:
        client.request("PUT", "/a", retry_busy=True)
    assert len(sent) == 2 and sleeps == [30]
    assert error.value.status_code == 500
    assert "not sent again" in str(error.value) and "index corruption" in str(error.value)


def test_a_line_of_damage_that_was_there_before_does_not_stop_the_retries(monkeypatch):
    import plex_api
    client, sent, sleeps = busy_client(monkeypatch, [PlexServerError("PUT /a failed: 500", 500)])
    client.error_reader = reader_of([CORRUPT_1])
    with pytest.raises(PlexServerError, match="500") as error:
        client.request("PUT", "/a", retry_busy=True)
    assert "not sent again" not in str(error.value)
    assert len(sent) == plex_api.BUSY_RETRY_SECONDS // plex_api.BUSY_PAUSE_SECONDS + 1


def test_a_locked_database_does_not_stop_the_retries(monkeypatch):
    client, sent, sleeps = busy_client(monkeypatch, [PlexServerError("PUT /a failed: 500", 500)] * 3 + ["done"])
    client.error_reader = reader_of([LOCKED_1], [LOCKED_1, LOCKED_2])
    assert client.request("PUT", "/a", retry_busy=True) == "done"
    assert len(sent) == 4


def test_a_log_that_cannot_be_read_does_not_stop_the_retries(monkeypatch):
    client, sent, sleeps = busy_client(monkeypatch, [PlexServerError("PUT /a failed: 500", 500)] * 2 + ["done"])
    client.error_reader = reader_of(OSError("no log"))
    assert client.request("PUT", "/a", retry_busy=True) == "done"


def test_the_log_is_read_only_after_a_failure(monkeypatch):
    client, sent, sleeps = busy_client(monkeypatch, ["done"])
    client.error_reader = lambda: pytest.fail("the log was read")
    assert client.request("PUT", "/a", retry_busy=True) == "done"
