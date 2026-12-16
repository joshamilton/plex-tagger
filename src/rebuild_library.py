################################################################################
### rebuild_library.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The rebuild of one Plex music library from its catalog, so that every track,
### album, and artist follows the standards of music-tagger. On the test server it
### empties the library, scans it again, renames the artist rows and album rows to
### the names of the catalog, merges artist rows of one name, and merges plain
### duplicate album rows. Then, with the server stopped, SQL separates album rows
### that hold more than one album folder and deletes all play state of the music
### and every row that points at an item that does not exist. The Plex API then
### writes every allowed tag (the track values too: disc, track number, and title)
### and empties and locks every other tag. The dry run compares the copies of the
### databases with the catalogs and predicts the work. It scans nothing.
### Every step of a run shows a numbered progress bar (plex_tagger_helper.py), and
### count_steps gives the number of steps of a run before it starts.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import collections
import contextlib
import csv
import logging
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from tqdm import tqdm

# Local imports
import library_compare as lc
import plex_sql
from plex_api import ALBUM_TYPE, ARTIST_TYPE, TRACK_TYPE, PlexClient, PlexServerError, redact_token
from plex_changes import Change, RunContext
from plex_data import (
    CatalogTrack,
    TestSet,
    check_extra_folders,
    is_below,
    plex_folder,
    read_catalog_tracks,
    read_extra_folders,
    read_test_set,
    relative_folder,
)
from plex_tagger_helper import (
    BYTE_UNIT,
    DATABASE_FILES,
    check_database,
    complete_bar,
    copy_file,
    show_notice,
    step_bar,
    step_or_note,
)
from scratch_server import CONTAINER_NAME

################################################################################
### Constants
################################################################################

DEFAULT_EXTRA_FOLDERS_FILE = Path("config") / "extra-library-folders.yml"
WORK_FOLDER_NAME = "rebuild_work"
TEST_LIBRARY_PREFIX = "rebuild-test-"

# Waits, in seconds. A scan of 16,000 FLAC tracks takes an hour, and emptying takes minutes.
FIRST_WAIT_SECONDS = 10
POLL_SECONDS = 30
# A poll that fails is tried again after RETRY_SECONDS. Once a scan or an emptying is near its end, the polls are
# at most QUIET_POLL_SECONDS apart, so a long --poll-seconds does not add whole intervals to the end of a step.
RETRY_SECONDS = 30
QUIET_POLL_SECONDS = 30
POLL_FAILURE_SECONDS = 1800
QUIET_POLLS = 3
ZERO_STABLE_SECONDS = 120
COUNT_STABLE_SECONDS = 300
SCAN_TIMEOUT_SECONDS = 48 * 3600
EMPTY_TIMEOUT_SECONDS = 12 * 3600
DELETE_TIMEOUT_SECONDS = 3600
MERGE_BATCH = 60

# The scan step: a folder of the catalog with more tracks than this is scanned in parts, so that one scanner process
# stays small. The scanner grows by 24 to 29 MiB for each 1,000 tracks and starts at 46 MiB (tested), so a part of 40,000
# tracks needs at most about 1.2 GB. A scanner of about 140,000 tracks was killed. Every part costs a pause for the scan
# and for the analysis of the database that Plex runs after it (about 1 to 3 minutes), and the analysis locks the
# database (see plex_api.BUSY_RETRY_SECONDS), so fewer and larger parts are better while the memory allows them.
SCAN_BATCH_TRACKS = 40000
# The seconds between two polls after the scan of one folder shows no activity (a round can scan hundreds of folders).
FOLDER_QUIET_POLL_SECONDS = 10
MISSING_TRACKS_FILE_NAME = "plex_tagger_missing_tracks.csv"
MISSING_TRACKS_SHOWN = 20
SHORT_FOLDERS_SHOWN = 10

# What the tests replace: the pause and the clock.
sleep = time.sleep
clock = time.monotonic

# The findings that are about the files and the catalog, not about Plex. They are reported and never fail a run.
REPORT_ONLY_KINDS = {"missing_track", "dot_folder"}

ITEM_TYPE_NAMES = lc.TYPE_NAMES

# The order of the kinds of change in the report (the order of the README). A kind that is not listed (the checks)
# comes after the listed kinds, by name, and check_finished is last.
ROW_ORDER = (
    ["rescan_track", "rescan_album", "rescan_artist", "artist_title", "album_title", "merge_artist", "merge_album",
     "repair_guid", "separate_album", "track_title", "track_number", "track_disc",
     "track_artist", "track_date", "track_genres", "album_date", "album_genres", "artist_genres",
     "sort_title_track", "sort_title_album", "sort_title_artist"]
    + sorted(lc.CLEAR_ROWS)
    + ["lock", "unlock", "delete_blobs", "delete_media", "delete_play_queue_items", "delete_play_queues", "delete_settings",
       "delete_taggings", "delete_views", "dot_folder", "missing_track", "skipped_track"]
)
# The rows of the rename step: artist rows and album rows that are renamed, and artist rows that are merged.
RENAME_ROWS = ["artist_title", "album_title", "merge_artist"]
# The rows that a fill step counts (the track title, number, disc, date, genre, artist, sort title, lock, unlock, and clear rows).
# A run writes "lock" with --locks on and "unlock" with --locks off (see unused_lock_row).
FILL_ROWS = (
    [lc.TRACK_TITLE_ROW, lc.TRACK_NUMBER_ROW, lc.DISC_ROW]
    + ["track_date", "album_date", "artist_genres", "album_genres", "track_genres", "track_artist"]
    + list(lc.SORT_TITLE_ROWS.values()) + ["lock", "unlock"] + lc.CLEAR_ROWS
)
# The rows that a dry run cannot count, because the scan decides them (the count of the row is empty).
SCAN_DECIDES_ROWS = [*RENAME_ROWS, "merge_album", "repair_guid", lc.TRACK_TITLE_ROW, lc.TRACK_NUMBER_ROW, lc.DISC_ROW, "lock", "unlock"]

# The number of steps of a run. Every bar and every one-line note is one step (plex_tagger_helper.next_step numbers
# them in the order of the run), and a note counts as a step, so the numbers never skip.
COPY_STEPS = 5  # copy and check the two Plex databases (4), copy the catalog (1)
COMPARE_STEPS = 1  # compare the copies with the catalogs, and count the deletes
SERVER_START_STEPS = 4  # stop the test server, load the two databases, start the test server
SCAN_TEST_LIBRARY_STEPS = 1  # scan the test library (a test set)
EMPTY_AND_SCAN_STEPS = 2  # empty a real library, scan it
MATCH_STEPS = 3  # read the library, rename artist and album rows (and merge artist rows), merge album rows
SQL_STEPS = 13  # see run_sql_step
FILL_STEPS = 2  # read the library, send the calls
CHECK_STEPS = 2  # read the library, check the standards
STOP_STEPS = 1  # stop the test server at the end
# The checks of the check step: the checks of lc.compare_library, and the second plan of the fill.
CHECK_PARTS = lc.COMPARE_CHECKS + 1
FINISHED_STEPS = 7  # copy and check the two finished databases (4), then check_finished: check the library file, check for leftovers, check the blobs file (3)

logger = logging.getLogger(__name__)

################################################################################
### The number of steps of a run
################################################################################

def count_steps(args) -> int:
    """Count N, the number of steps that a run shows, before the run starts.

    The number depends on the kind of run only: a dry run or not, and a test set or the real library. A real run
    empties and scans the library and writes the finished databases. A run on a test set makes one test library
    and writes the finished databases only with --keep-test-library.

    Args:
        args: The parsed arguments (dry_run, test_set, keep_test_library)

    Returns:
        The number of steps
    """
    steps = COPY_STEPS + COMPARE_STEPS
    if args.dry_run:
        return steps
    scan_steps = SCAN_TEST_LIBRARY_STEPS if args.test_set is not None else EMPTY_AND_SCAN_STEPS
    steps += SERVER_START_STEPS + SQL_STEPS + STOP_STEPS
    steps += scan_steps + MATCH_STEPS + FILL_STEPS + CHECK_STEPS
    if args.test_set is None or args.keep_test_library:
        steps += FINISHED_STEPS
    return steps

################################################################################
### Targets: the library that the run works on
################################################################################

@dataclass
class Target:
    """The library that is rebuilt: a real section, or a test library made from a test set.

    Attributes:
        library: "lossless" or "lossy"
        name: The name of the library
        section: The Plex section id (0 for a test library that is not made yet)
        folders: The folders of the library. A test library has the folders of its set.
        extra_folders: The folders that the scan skips (their names start with a dot), from the config file
        tracks: The catalog tracks of the library, or of the test set
        expected: The values that the catalog calls for
        is_test: True for a test library
    """

    library: str
    name: str
    section: int
    folders: list[str]
    extra_folders: list[str]
    tracks: list[CatalogTrack]
    expected: lc.Expected
    is_test: bool = False

    def all_folders(self) -> list[str]:
        """The folders of the library with the extra folders added (each once)."""
        return self.folders + [folder for folder in self.extra_folders if folder not in self.folders]


def read_section_folders(context: RunContext, section: int) -> list[str]:
    """Read the folders of a library section from the working copy of the database.

    Args:
        context: The context of the run
        section: The Plex section id

    Returns:
        The folders, as NFC text without a closing slash
    """
    rows = context.library_database.execute(
        "SELECT root_path FROM section_locations WHERE library_section_id = ? ORDER BY id", (section,)
    ).fetchall()
    return [unicodedata.normalize("NFC", row[0]).rstrip("/") for row in rows]


def build_targets(context: RunContext) -> list[Target]:
    """Make the targets of a run from the arguments, the database copy, and the catalog.

    The list holds one target, the library of the run. Without --test-set it is the music section of the
    library. With --test-set it is a test library made from the folders of the set.

    Args:
        context: The context of the run

    Returns:
        The targets (one)

    Raises:
        FileNotFoundError: If the config file or the test set file does not exist
        ValueError: If a file is wrong, or the library has more than one section
    """
    library = context.library
    extra_by_library = read_extra_folders(context.args.extra_folders_file)
    test_set: Optional[TestSet] = read_test_set(context.args.test_set) if context.args.test_set else None
    if test_set is not None and test_set.library != library:
        raise ValueError(f"The test set is for the {test_set.library} library, which --library leaves out")
    all_tracks = read_catalog_tracks(context.catalog, library)
    check_extra_folders(extra_by_library[library], library, all_tracks)
    if test_set is None:
        if len(context.sections) != 1:
            raise ValueError(
                f"The {library} library has {len(context.sections)} music sections, and the run works on exactly one"
            )
        section = context.sections[0]
        folders = read_section_folders(context, section)
        name = f"the {library} library"
        tracks = all_tracks
        extras = extra_by_library[library]
    else:
        section = 0
        folders = test_set.folders
        name = TEST_LIBRARY_PREFIX + test_set.name
        relative = [relative_folder(folder, library) for folder in folders]
        tracks = [track for track in all_tracks if any(is_below(track.path, folder) for folder in relative)]
        extras = [
            folder for folder in extra_by_library[library]
            if any(is_below(relative_folder(folder, library), item) for item in relative)
        ]
        if not tracks:
            raise ValueError(f"The catalog of the {library} library has no track below the folders of the test set")
    return [Target(library, name, section, folders, extras, tracks, lc.build_expected(library, tracks), test_set is not None)]

################################################################################
### Report rows
################################################################################

def make_change(name: str, count: Optional[int], method: str = "api", status: str = "planned", message: str = "") -> Change:
    """Make one row of the report."""
    return Change(name, count, method, status, message)


def set_row(
    changes: list[Change], name: str, count: Optional[int], method: str = "api", status: str = "applied",
    message: str = "",
) -> Change:
    """Update the row of a name, or add it when there is none.

    Args:
        changes: The rows of the report
        name: The name of the row (the column item_type)
        count: The count
        method: "api", "sql", or empty
        status: The status
        message: The message

    Returns:
        The row
    """
    for change in changes:
        if change.item_type == name:
            change.count, change.method, change.status, change.message = count, method, status, message
            return change
    change = make_change(name, count, method, status, message)
    changes.append(change)
    return change


def sort_rows(changes: list[Change]) -> None:
    """Put the rows in the order of the report: by kind (ROW_ORDER), then the checks by name, then check_finished."""
    def key(change: Change) -> tuple:
        position = ROW_ORDER.index(change.item_type) if change.item_type in ROW_ORDER else len(ROW_ORDER)
        return (change.item_type == "check_finished", position, change.item_type)

    changes.sort(key=key)


def examples_message(examples: list[tuple[str, str, str]]) -> str:
    """Write the examples of a finding as text for the report."""
    return " | ".join(f"{where}: {old} -> {new}" for where, old, new in examples)


def write_missing_tracks_file(rows: list[tuple[str, str]], output_dir: Path) -> Path:
    """Write the tracks that Plex lacks to their own CSV file (columns: path, reason).

    Args:
        rows: The path of each track (below the library folder) and the reason
        output_dir: The output folder of the run

    Returns:
        The file
    """
    path = output_dir / MISSING_TRACKS_FILE_NAME
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["path", "reason"])
        writer.writerows(rows)
    return path


def finding_rows(findings: lc.Findings, output_dir: Optional[Path] = None) -> list[Change]:
    """Make one row of the report for each kind of finding.

    A difference between Plex and the catalog is a failed check (check_<kind>). A problem of the files or
    of the catalog (REPORT_ONLY_KINDS) is reported and skipped: the run does not change it. The tracks that
    Plex lacks (missing_track) go to their own file when there is an output folder. The row and the log then
    hold the count, the first MISSING_TRACKS_SHOWN paths, and the name of the file.

    Args:
        findings: The findings of one comparison
        output_dir: The output folder of the run, or None to put every example in the row

    Returns:
        The rows
    """
    rows = []
    for kind, finding in findings.by_kind.items():
        examples = finding.examples
        if kind == "missing_track" and output_dir is not None:
            file = write_missing_tracks_file([(where, f"{old}; {new}") for where, old, new in examples], output_dir)
            message = examples_message(examples[:MISSING_TRACKS_SHOWN])
            if len(examples) > MISSING_TRACKS_SHOWN:
                message += f" | and {len(examples) - MISSING_TRACKS_SHOWN} more"
            message += f" (all of them: {file.name})"
        else:
            message = examples_message(examples)
        logger.warning(f"{kind}, {finding.count} item(s): {message}")
        if kind in REPORT_ONLY_KINDS:
            rows.append(make_change(kind, finding.count, "", "skipped", message))
        else:
            rows.append(make_change(f"check_{kind}", finding.count, "api", "failed", message))
    return rows


def find_unlisted_dot_folders(target: Target) -> list[str]:
    """Find the folders whose names start with a dot that the config file does not cover.

    The scan skips such a folder when it finds it below a library folder.

    Args:
        target: The library

    Returns:
        The folders below the library folder, sorted
    """
    listed = [relative_folder(folder, target.library) for folder in target.extra_folders]
    found = set()
    for track in target.tracks:
        parts = track.path.split("/")[:-1]
        for number, part in enumerate(parts):
            if part.startswith("."):
                folder = "/".join(parts[:number + 1])
                if not any(is_below(folder, item) for item in listed):
                    found.add(folder)
                break
    return sorted(found)


def catalog_rows(target: Target) -> list[Change]:
    """Make the rows of the problems that the catalog and the folders show: skipped tracks and unlisted dot folders.

    Args:
        target: The library

    Returns:
        The rows (written only when the count is above 0). Their status is "skipped": the run does not change them.
    """
    rows = []
    skipped = list(target.expected.skipped.items())
    if skipped:
        message = " | ".join(f"{reason}: {path}" for path, reason in skipped)
        logger.warning(f"skipped_track, {len(skipped)} track(s): {message}")
        rows.append(make_change("skipped_track", len(skipped), "", "skipped", message))
    dot_folders = find_unlisted_dot_folders(target)
    if dot_folders:
        rows.append(
            make_change("dot_folder", len(dot_folders), "", "skipped", " | ".join(dot_folders))
        )
    return rows


def music_sections(context: RunContext, targets: list[Target]) -> list[int]:
    """Give the Plex section ids of the music library that the SQL step covers.

    These are the music sections of the library of the run. A test library is added. In a run on a test set
    the real sections of the copy are covered too, so that the test shows the result on real play state.

    Args:
        context: The context of the run
        targets: The library of the run

    Returns:
        The section ids, sorted
    """
    sections = set(context.sections)
    sections.update(target.section for target in targets if target.is_test and target.section)
    return sorted(sections)


def deletion_rows(
    sections: list[int], deletions: plex_sql.Deletions, views: dict[int, int], status: str,
) -> list[Change]:
    """Make the rows of the delete step.

    Args:
        sections: The section ids of the music library
        deletions: The counts of the rows to delete (or deleted)
        views: The rows of metadata_item_views of each section
        status: "planned" or "applied"

    Returns:
        The rows: one for each table, and the plays of the library
    """
    if deletions.media():
        logger.info(
            f"delete_media: media_items {deletions.media_items}, media_parts {deletions.media_parts}, "
            f"media_streams {deletions.media_streams}"
        )
    return [
        make_change("delete_settings", deletions.settings, "sql", status),
        make_change("delete_play_queue_items", deletions.play_queue_items, "sql", status),
        make_change("delete_play_queues", deletions.play_queues, "sql", status),
        make_change("delete_taggings", deletions.taggings, "sql", status),
        make_change("delete_media", deletions.media(), "sql", status),
        make_change("delete_blobs", deletions.blobs, "sql", status),
        make_change("delete_views", sum(views.get(section, 0) for section in sections), "sql", status),
    ]

################################################################################
### The dry run
################################################################################

def find_changes(context: RunContext) -> list[Change]:
    """Compare the database copies with the catalogs and predict the work. Nothing is changed or scanned.

    Args:
        context: The context of the run

    Returns:
        The rows of the report, in the order of the report, all with the status "planned" (the rows about
        the files and the catalog have the status "skipped"). The counts of the fill are the most that a scan
        leaves to do, and the counts of the deletes are what the copies hold.
    """
    changes: list[Change] = []
    targets = build_targets(context)
    # One tick for the library, and one for the count of the deletes.
    with step_bar("Comparing with the catalog, counting deletes", len(targets) + 1, "part") as bar:
        for target in targets:
            snapshot = None
            if target.section:
                snapshot = lc.read_snapshot_from_database(context.library_database, target.section, target.library)
            changes.extend(estimate_rows(target, snapshot, locks_are_on(context)))
            changes.extend(catalog_rows(target))
            bar.update(1)
        sections = music_sections(context, targets)
        deletions = plex_sql.count_deletions(context.library_database, sections)
        deletions.blobs = plex_sql.count_orphan_blobs_in_copies(context.paths["blobs"], context.paths["library"])
        views = plex_sql.count_views_by_section(context.library_database, sections)
        changes.extend(deletion_rows(sections, deletions, views, "planned"))
        bar.update(1)
    changes.append(make_change("check_finished", 0, "sql"))
    sort_rows(changes)
    logger.info(f"{len(changes)} row(s) in the dry run")
    return changes


def locks_are_on(context: RunContext) -> bool:
    """Say whether the run locks the fields that it sets (--locks on, the default)."""
    return getattr(context.args, "locks", "on") == "on"


def unused_lock_row(lock_fields: bool) -> str:
    """The name of the row of the report that a run does not write: unlock with locks on, lock with locks off."""
    return "unlock" if lock_fields else "lock"


def estimate_rows(target: Target, snapshot: Optional[lc.Snapshot], lock_fields: bool = True) -> list[Change]:
    """Make the rows of the library for the dry run. The counts are the most that a scan leaves to do.

    The scan sets some values itself (the track artist in part). The sort titles and the values to clear are
    counted in the copy of the database, because Plex computes and keeps them the same way. A test library
    is not in the copy, so these counts are 0 for it.

    Args:
        target: The library
        snapshot: The copy of the database for this library, or None
        lock_fields: The choice of --locks (True for on). It decides whether the row is lock or unlock

    Returns:
        The rows
    """
    expected = target.expected
    counts = collections.Counter()
    if snapshot is not None:
        plan = lc.FillPlan()
        for item in snapshot.items.values():
            lc.plan_clears(plan, item)
            if item.title_sort != item.title:
                counts[lc.SORT_TITLE_ROWS[item.item_type]] += 1
        counts.update(lc.fill_counts(plan))
    counts["track_date"] = sum(1 for track in target.tracks if track.year is not None)
    counts["album_date"] = sum(1 for album in expected.albums.values() if album.date)
    counts["album_genres"] = sum(1 for album in expected.albums.values() if album.genres)
    counts["artist_genres"] = sum(1 for genres in expected.artists.values() if genres)
    counts["track_genres"] = sum(1 for track in target.tracks if lc.track_genres(track))
    counts["track_artist"] = len(target.tracks)
    rows = [
        make_change("rescan_track", len(expected.tracks), "api"),
        make_change("rescan_album", len(expected.albums), "api"),
        make_change("rescan_artist", len(expected.artists), "api"),
        *[make_change(name, None, "api") for name in RENAME_ROWS],
        make_change("merge_album", None, "api"),
        make_change("repair_guid", None, "sql"),
        make_change("separate_album", len(lc.predict_rows(expected)), "sql"),
    ]
    logger.info(
        f"A dry run does not predict {', '.join(name for name in SCAN_DECIDES_ROWS if name != unused_lock_row(lock_fields))} (the scan decides them), and separate_album "
        "is the most that a scan can mix, predicted from the catalog"
    )
    for name in FILL_ROWS:
        if name == unused_lock_row(lock_fields) or (name in lc.CLEAR_ROWS and not counts[name]):
            continue
        if name in SCAN_DECIDES_ROWS:
            rows.append(make_change(name, None, "api"))
        else:
            rows.append(make_change(name, counts[name], "api"))
    return rows

################################################################################
### Waits
################################################################################

def describe_write_ahead_log(client: PlexClient) -> str:
    """Say how large the write-ahead log of the Plex library database is, for the log of a poll.

    SQLite keeps the changes of the database in the file <database>-wal until it writes them into the database.
    After a failed run the file was 2.5 GB, from one cycle that never restarted (a healthy scan keeps it below a few
    MiB). The size is read from the file system only, and the database is not opened. The client has a database file
    only in the container on the NAS.

    Args:
        client: The client of the test server

    Returns:
        For example "; write-ahead log 12 MiB", or an empty text when the client has no database file or the file
        is not there
    """
    database_file = getattr(client, "database_file", None)
    if database_file is None:
        return ""
    try:
        size = database_file.with_name(database_file.name + "-wal").stat().st_size
    except OSError:
        return ""
    return f"; write-ahead log {size / 1024 / 1024:.0f} MiB"


def read_counts(client: PlexClient, section: int) -> tuple[int, int, int]:
    """Read the number of artists, albums, and tracks of a library.

    Args:
        client: The client of the test server
        section: The Plex section id

    Returns:
        The three numbers
    """
    return (
        client.count_items(section, ARTIST_TYPE),
        client.count_items(section, ALBUM_TYPE),
        client.count_items(section, TRACK_TYPE),
    )


class PollTolerance:
    """Allow polls of the library to fail for a while, one object for each wait.

    A poll only reads, so a poll that fails is skipped. The wait must not count it as quiet, as zero, or as unchanged.
    A series of failed polls that lasts POLL_FAILURE_SECONDS stops the wait, and so does an answer with an
    HTTP status other than 503 (a 400 or 404 is not a slow server).
    """

    def __init__(self) -> None:
        """Start with no failed poll."""
        self.first_failure: Optional[float] = None

    def failed(self, error: PlexServerError, what: str) -> None:
        """Note a failed poll.

        Args:
            error: The error of the poll
            what: What is waited for, for the log

        Raises:
            PlexServerError: The error itself, when it has an HTTP status other than 503, or when the series
                of failed polls is POLL_FAILURE_SECONDS old
        """
        if error.status_code is not None and error.status_code != 503:
            raise error
        now = clock()
        if self.first_failure is None:
            self.first_failure = now
        seconds = now - self.first_failure
        if seconds >= POLL_FAILURE_SECONDS:
            raise error
        logger.warning(f"{what}: a poll failed ({error}); it is tried again in {RETRY_SECONDS} seconds ({seconds:.0f} seconds since the first failure)")

    def succeeded(self) -> None:
        """End the series of failed polls."""
        self.first_failure = None


def set_folders_and_wait(
    client: PlexClient, section: int, folders: list[str], what: str, on_poll: Optional[Callable[[], None]] = None,
    poll_seconds: float = POLL_SECONDS,
) -> None:
    """Set the folders of a library and wait until Plex answers the call.

    Plex does part of the work inside the call. On a library of 224,226 tracks, setting an empty folder took about
    20 minutes (about 190 items per second marked as deleted) before Plex answered, and a client that gave up after
    30 seconds stopped the run (tested, docs/plex-access.md, section 3, item 10). The call runs in a background
    thread with the timeout of the emptying wait. The main thread calls on_poll at every poll, so the bar of the
    step moves.

    Args:
        client: The client of the test server
        section: The Plex section id
        folders: The absolute folders of the library
        what: The library, for the log
        on_poll: A function that sets the bar (default: none). A Plex error in it is logged and ignored.
        poll_seconds: The seconds between two calls of on_poll (default: POLL_SECONDS)

    Raises:
        PlexServerError: If Plex answers the call with an error status
    """
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(client.set_section_folders, section, folders, EMPTY_TIMEOUT_SECONDS)
        while True:
            try:
                future.result(timeout=poll_seconds)
                return
            except FutureTimeoutError:
                pass
            except PlexServerError as e:
                if e.status_code is not None:
                    raise
                logger.warning(f"{what}: the call that sets the folders got no answer ({e}); the waits that follow decide what happens next")
                return
            if on_poll is not None:
                try:
                    on_poll()
                except PlexServerError as e:
                    logger.info(f"{what}: a count failed while the folders were set: {e}")


def wait_for_scan(
    client: PlexClient, section: int, what: str, expect_items: bool = True, bar: Optional[tqdm] = None,
    poll_seconds: float = POLL_SECONDS, count_analyzed: Optional[Callable[[], int]] = None,
    quiet_poll_seconds: float = QUIET_POLL_SECONDS, analysis_in_note: bool = False,
) -> None:
    """Wait until a library has finished scanning.

    The field refreshing of the library is true while it scans (tested). The wait starts
    with a pause, because the field is not true at once, and it ends after several polls
    in a row that show no scan. A library that is created while another one scans can
    stay empty, so when it is still empty after the first pause the scan is started again.
    A poll that fails is skipped and tried again (PollTolerance).

    Args:
        client: The client of the test server
        section: The Plex section id
        what: What is scanned, for the log
        expect_items: True when the scan must find items
        bar: A progress bar to set to the number of tracks that the library holds, or None
        poll_seconds: The seconds between two polls while the library scans. After a poll that shows no scan the
            polls are at most QUIET_POLL_SECONDS apart.
        count_analyzed: A function that gives the number of tracks that Plex has analyzed, or None for no
            progress of the analysis. After the scan has found all tracks (the track count is the same in two
            polls) Plex analyzes them, and the library keeps refreshing until that is done. The bar then starts
            again with the number of tracks as its total, and the log shows the progress and the time left.
        quiet_poll_seconds: The most seconds between two polls after a poll that shows no scan (default:
            QUIET_POLL_SECONDS). The scan of one small folder uses a shorter time, so that a round of many folders
            does not wait a minute and a half for each.
        analysis_in_note: True to keep the bar on the tracks of the whole step while Plex analyzes, and to show the
            analysis as a note at the end of the bar ("analyzing 120 of 900"). The default (False) starts the bar
            again for the analysis, with the tracks that the library holds as its total.

    Raises:
        PlexServerError: If the scan does not end in time, or the polls keep failing
    """
    deadline = clock() + SCAN_TIMEOUT_SECONDS
    sleep(FIRST_WAIT_SECONDS)
    quiet = 0
    forced = False
    tolerance = PollTolerance()
    last_tracks: Optional[int] = None
    analysis: Optional[ProgressClock] = None
    while True:
        try:
            refreshing = client.section_is_refreshing(section)
            counts = read_counts(client, section)
            analyzed = None
            if count_analyzed is not None and refreshing and counts[2] and counts[2] == last_tracks:
                analyzed = count_analyzed()
        except PlexServerError as e:
            tolerance.failed(e, what)
            if clock() > deadline:
                raise PlexServerError(f"{what}: the scan did not end in {SCAN_TIMEOUT_SECONDS // 3600} hours") from None
            sleep(RETRY_SECONDS)
            continue
        tolerance.succeeded()
        last_tracks = counts[2]
        if analyzed is not None:
            if analysis is None:
                analysis = ProgressClock(counts[2], analyzed, clock())
                if not analysis_in_note:
                    restart_bar(bar, counts[2], "Scanning", "Analyzing")
            if bar is not None and not analysis_in_note and analysis.total != counts[2]:
                bar.total = counts[2]
            analysis.total = counts[2]
            if analysis_in_note:
                show_progress(bar, counts[2])
                show_note(bar, f"analyzing {analyzed} of {counts[2]}")
            else:
                show_progress(bar, analyzed)
            logger.info(f"{what}: {analysis.describe(analyzed, clock())}{describe_write_ahead_log(client)}")
        else:
            show_progress(bar, counts[2])
            show_note(bar, "")
            logger.info(
                f"{what}: {'scanning' if refreshing else 'quiet'}; {counts[0]} artists, {counts[1]} albums, "
                f"{counts[2]} tracks{describe_write_ahead_log(client)}"
            )
        if refreshing:
            quiet = 0
        else:
            if expect_items and not forced and counts == (0, 0, 0):
                logger.info(f"{what}: no scan is running and the library is empty, so a scan is started")
                client.scan_section(section)
                forced = True
                sleep(FIRST_WAIT_SECONDS)
                continue
            quiet += 1
            if quiet >= QUIET_POLLS:
                return
        if clock() > deadline:
            raise PlexServerError(f"{what}: the scan did not end in {SCAN_TIMEOUT_SECONDS // 3600} hours")
        sleep(poll_seconds if refreshing else min(poll_seconds, quiet_poll_seconds))


class ProgressClock:
    """The progress of work that Plex does by itself (the analysis after a scan, the soft delete): the rate and the time left."""

    def __init__(
        self, total: int, first_done: int, started_at: float, label: str = "analyzing", unit: str = "tracks",
        finished: str = "all tracks are analyzed",
    ) -> None:
        """
        Args:
            total: The number of items to do
            first_done: The number of items that were done when the work was first seen
            started_at: The clock time of that first reading
            label: What Plex does, for the start of the line
            unit: The name of the items, plural
            finished: What the line says when all items are done
        """
        self.total = total
        self.first_done = first_done
        self.started_at = started_at
        self.label = label
        self.unit = unit
        self.finished = finished

    def describe(self, done: int, now: float) -> str:
        """Write the line of the log: the tracks done, the percent, the rate, and the time left.

        Args:
            done: The number of tracks that are analyzed now
            now: The clock time of this reading

        Returns:
            The text, for example "analyzing; 9559 of 17631 tracks (54%), 8.5 per second, about 16 minutes left"
        """
        percent = 100 * done // self.total if self.total else 100
        text = f"{self.label}; {done} of {self.total} {self.unit} ({percent}%)"
        if done >= self.total:
            return text + f", {self.finished}; waiting for Plex to finish"
        seconds = now - self.started_at
        rate = (done - self.first_done) / seconds if seconds > 0 else 0
        if rate <= 0:
            return text + ", no rate yet"
        seconds_left = (self.total - done) / rate
        if seconds_left < 60:
            count = max(1, round(seconds_left))
            left = f"{count} second{'s' if count != 1 else ''}"
        else:
            minutes = round(seconds_left / 60)
            left = f"{minutes} minute{'s' if minutes != 1 else ''}"
        return text + f", {rate:.1f} per second, about {left} left"


def restart_bar(bar: Optional[tqdm], total: int, old_word: str, new_word: str) -> None:
    """Start the bar again for the next phase of a step: zero done, the time used from zero, and a new word in the text."""
    if bar is None:
        return
    bar.reset(total=total)
    description = getattr(bar, "desc", "")
    if description:
        bar.set_description_str(description.replace(old_word, new_word, 1))


def show_note(bar: Optional[tqdm], text: str) -> None:
    """Set the note at the end of a progress bar (nothing when there is no bar, or the bar has no notes)."""
    if bar is not None and hasattr(bar, "set_postfix_str"):
        bar.set_postfix_str(text, refresh=False)


def show_progress(bar: Optional[tqdm], tracks: int) -> None:
    """Set a progress bar to a number of tracks, at most its total (nothing when there is no bar)."""
    if bar is not None:
        total = getattr(bar, "total", None)
        bar.n = min(tracks, total) if total else tracks
        bar.refresh()


def wait_for_empty(
    client: PlexClient, section: int, what: str, bar: Optional[tqdm] = None, poll_seconds: float = POLL_SECONDS
) -> None:
    """Wait until a library has no artists, albums, or tracks, and stays empty.

    emptyTrash runs past the timeout of the client and ends in the background (tested).
    A poll that fails is skipped and tried again (PollTolerance).

    Args:
        client: The client of the test server
        section: The Plex section id
        what: What is emptied, for the log
        bar: A progress bar whose total is the number of tracks that the library held. It is set to the
            number of tracks that are gone. Default: none.
        poll_seconds: The seconds between two polls while the library holds items. Once it is empty the
            polls are at most QUIET_POLL_SECONDS apart.

    Raises:
        PlexServerError: If the library is not empty in time, or the polls keep failing
    """
    deadline = clock() + EMPTY_TIMEOUT_SECONDS
    empty_since: Optional[float] = None
    tolerance = PollTolerance()
    progress: Optional[ProgressClock] = None
    while True:
        try:
            counts = read_counts(client, section)
        except PlexServerError as e:
            tolerance.failed(e, what)
            if clock() > deadline:
                raise PlexServerError(f"{what}: the library was not empty after {EMPTY_TIMEOUT_SECONDS // 3600} hours") from None
            sleep(RETRY_SECONDS)
            continue
        tolerance.succeeded()
        if progress is None:
            total = (getattr(bar, "total", None) if bar is not None else None) or counts[2]
            progress = ProgressClock(total, total - counts[2], clock(), "removing the trash", "tracks", "all tracks are removed")
        removed = max(0, progress.total - counts[2])
        logger.info(f"{what}: {progress.describe(removed, clock())}; {counts[0]} artists, {counts[1]} albums, {counts[2]} tracks left")
        if bar is not None:
            show_progress(bar, (getattr(bar, "total", None) or 0) - counts[2])
        if counts == (0, 0, 0):
            empty_since = clock() if empty_since is None else empty_since
            if clock() - empty_since >= ZERO_STABLE_SECONDS:
                return
        else:
            empty_since = None
        if clock() > deadline:
            raise PlexServerError(f"{what}: the library was not empty after {EMPTY_TIMEOUT_SECONDS // 3600} hours")
        sleep(min(poll_seconds, QUIET_POLL_SECONDS) if counts == (0, 0, 0) else poll_seconds)


def wait_for_stable_counts(
    client: PlexClient, section: int, what: str, bar: Optional[tqdm] = None, poll_seconds: float = POLL_SECONDS
) -> tuple[int, int, int]:
    """Wait until the counts of a library do not change for several minutes.

    The counts only grow after a scan, so two equal reads with no change between them are enough. A poll that
    fails is skipped and tried again (PollTolerance), and its time counts as time without a change only
    when a later poll shows the same counts.

    Args:
        client: The client of the test server
        section: The Plex section id
        what: The library, for the log
        bar: A progress bar to set to the number of tracks that the library holds, or None
        poll_seconds: The most seconds between two polls (the wait is short, so it never sleeps longer than
            QUIET_POLL_SECONDS)

    Returns:
        The counts

    Raises:
        PlexServerError: If the counts keep changing, or the polls keep failing
    """
    deadline = clock() + SCAN_TIMEOUT_SECONDS
    tolerance = PollTolerance()
    last: Optional[tuple[int, int, int]] = None
    changed_at = clock()
    while True:
        try:
            counts = read_counts(client, section)
        except PlexServerError as e:
            tolerance.failed(e, what)
            sleep(RETRY_SECONDS)
            continue
        tolerance.succeeded()
        if last is None or counts != last:
            if last is None:
                show_notice(f"{what}: the scan has ended; waiting {COUNT_STABLE_SECONDS} seconds for the counts to stay the same", logger)
            else:
                show_progress(bar, counts[2])
                show_notice(
                    f"{what}: {counts[0]} artists, {counts[1]} albums, {counts[2]} tracks (the counts changed, so the wait of "
                    f"{COUNT_STABLE_SECONDS} seconds starts again)", logger
                )
            last, changed_at = counts, clock()
        elif clock() - changed_at >= COUNT_STABLE_SECONDS:
            return last
        else:
            logger.info(f"{what}: settling; the counts are unchanged for {int(clock() - changed_at)} of {COUNT_STABLE_SECONDS} seconds")
        if clock() > deadline:
            raise PlexServerError(f"{what}: the counts did not settle")
        sleep(min(poll_seconds, QUIET_POLL_SECONDS))

################################################################################
### The empty step and the scan step: empty the library and scan it again
################################################################################

@contextlib.contextmanager
def watching(counter):
    """Let the counter of the soft delete read the log in its own thread during the block (nothing for None)."""
    if counter is None:
        yield
    else:
        with counter.watch():
            yield


def make_soft_delete_poll(
    counter, bar: Optional[tqdm], total: int, what: str, client: PlexClient, section: int
) -> Callable[[], None]:
    """Make the function that the wait calls at every poll while Plex marks the items of a library as deleted.

    The counts of the API do not change during this phase, so the progress comes from the log of the test server
    (SoftDeleteCounter). Without a counter, or when the log cannot be read, the bar follows the track count, as
    it did before (it moves only when Plex has removed the items).

    Args:
        counter: The SoftDeleteCounter, or None
        bar: The bar of the step, or None
        total: The number of tracks of the library before the call
        what: The library, for the log
        client: The client of the test server
        section: The Plex section id

    Returns:
        The function for on_poll
    """
    state = {"counter": counter}
    clock_of_work = ProgressClock(total, 0, clock(), "marking items as deleted", "items", "all items are marked")

    def poll() -> None:
        active = state["counter"]
        if active is not None:
            try:
                done = active.update()
            except OSError as e:
                logger.warning(f"{what}: the log of the test server cannot be read ({e}), so the progress of the soft delete is not shown")
                state["counter"] = None
            else:
                show_progress(bar, done)
                logger.info(f"{what}: {clock_of_work.describe(done, clock())}")
                return
        show_progress(bar, total - client.count_items(section, TRACK_TYPE))

    return poll


def empty_library(context: RunContext, target: Target) -> list[str]:
    """Empty a library and keep its section id (tested, docs/plex-access.md, section 3, item 10).

    The folder of the library is set to an empty folder in the container, the library scans (and
    marks everything as missing), and the trash is emptied. This is one numbered step. Its bar counts the
    tracks that are gone, or it is a one-line note when the library holds no track.

    Args:
        context: The context of the run
        target: The library

    Returns:
        The folders that the library had

    Raises:
        PlexServerError: If a call fails or a wait ends
    """
    client = context.client
    poll_seconds = context.args.poll_seconds
    section = client.find_section(target.section)
    if section is None:
        raise PlexServerError(f"The test server has no library {target.section} ({target.name})")
    recorded = [location["path"] for location in section.get("Location", [])]
    with step_or_note(
        f"Emptying {target.name}", client.count_items(target.section, TRACK_TYPE), "track", "the library has no track"
    ) as bar:
        logger.info(f"{target.name}: the library has {len(recorded)} folder(s); it is emptied")
        empty_folder = context.scratch.make_empty_folder()
        total = getattr(bar, "total", None) or 0
        counter = context.scratch.soft_delete_counter() if total else None
        with watching(counter):
            set_folders_and_wait(
                client, target.section, [empty_folder], target.name,
                on_poll=make_soft_delete_poll(counter, bar, total, target.name, client, target.section),
                poll_seconds=poll_seconds,
            )
        wait_for_scan(client, target.section, f"{target.name} (empty folder)", expect_items=False, poll_seconds=poll_seconds)
        restart_bar(bar, total, "Emptying", "Removing")
        client.empty_trash(target.section)
        wait_for_empty(client, target.section, target.name, bar=bar, poll_seconds=poll_seconds)
    return recorded


@dataclass
class ScanUnit:
    """One folder that a rescan covers, and the catalog tracks that it is responsible for.

    Attributes:
        folder: The folder below the library folder ("" is the whole library)
        paths: The catalog paths (below the library folder) of the tracks that this folder holds directly or,
            for a folder that was not split, below it
    """

    folder: str
    paths: list[str]


def split_scan_folder(folder: str, paths: list[str], max_tracks: int) -> list[ScanUnit]:
    """Cut a folder into parts of at most max_tracks tracks, by its sub-folders.

    A scan of a folder reads everything below it. Tracks that lie directly in a folder that was split get a
    unit of the folder itself, which cannot be smaller than the folder.

    Args:
        folder: The folder below the library folder ("" for the library)
        paths: The catalog paths below that folder
        max_tracks: The most tracks of one part

    Returns:
        The units, in the order of the paths
    """
    if len(paths) <= max_tracks:
        return [ScanUnit(folder, paths)]
    depth = len(folder.split("/")) if folder else 0
    direct: list[str] = []
    children: dict[str, list[str]] = {}
    for path in paths:
        parts = path.split("/")
        if len(parts) - 1 == depth:
            direct.append(path)
        else:
            children.setdefault(parts[depth], []).append(path)
    units = [ScanUnit(folder, direct)] if direct else []
    for name in sorted(children):
        units.extend(split_scan_folder(f"{folder}/{name}" if folder else name, children[name], max_tracks))
    return units


def plan_scan_units(target: Target, max_tracks: int = SCAN_BATCH_TRACKS) -> list[ScanUnit]:
    """Plan the folders of the rescans from the catalog.

    The tracks below a folder of the extra folders (names that start with a dot, which a scan of the folder
    above skips) belong to that extra folder. Every other track belongs to the library folder, which is cut
    into parts of at most max_tracks tracks.

    Args:
        target: The library
        max_tracks: The most tracks of one part (SCAN_BATCH_TRACKS)

    Returns:
        The units
    """
    extras = [relative_folder(folder, target.library) for folder in target.extra_folders]
    ordinary: list[str] = []
    by_extra: dict[str, list[str]] = {extra: [] for extra in extras}
    for path in sorted(target.expected.tracks):
        home = next((extra for extra in extras if is_below(path, extra)), None)
        (ordinary if home is None else by_extra[home]).append(path)
    units = split_scan_folder("", ordinary, max_tracks) if ordinary else []
    for extra, paths in by_extra.items():
        if paths:
            units.extend(split_scan_folder(extra, paths, max_tracks))
    return units


def stop_and_read_track_paths(context: RunContext, target: Target) -> set[str]:
    """Stop the test server cleanly and read the paths of the tracks that Plex holds. The server stays stopped.

    Args:
        context: The context of the run
        target: The library

    Returns:
        The paths below the library folder
    """
    scratch = context.scratch
    scratch.stop_container(require_clean=True)
    return plex_sql.read_track_paths(scratch.database_dir / DATABASE_FILES["library"], target.section, target.library)


def start_again(context: RunContext) -> None:
    """Start the stopped test server, replace the client of the run, and record the start time."""
    context.scratch.start_container()
    context.client = context.scratch.client
    context.state["server_started_at"] = context.scratch.started_at()


def check_before_rescan(context: RunContext, target: Target, all_folders: list[str], last_counts: tuple[int, int, int]) -> None:
    """Stop the run unless the test server is still the one that this run loaded and scanned.

    The checks: (1) the machine identifier is the one recorded when the run started the server, (2) the container
    has the start time that the run recorded when it last started the server, (3) the library exists and its
    folders are the ones that the run set, (4) the counts are not lower than at the last poll.

    Args:
        context: The context of the run
        target: The library
        all_folders: The folders that the run set for the library (with the extra folders)
        last_counts: The counts of artists, albums, and tracks at the last poll

    Raises:
        PlexServerError: If a check fails. The message names the check.
    """
    client = context.client
    identifier = context.state.get("machine_identifier")
    if identifier is not None and client.get_machine_identifier() != identifier:
        raise PlexServerError(
            f"{target.name}: no rescan, because the server at the test address is not the server that this run loaded (check 1, machine identifier)"
        )
    started = context.state.get("server_started_at")
    if started is not None and context.scratch.started_at() != started:
        raise PlexServerError(
            f"{target.name}: no rescan, because the container {CONTAINER_NAME} was stopped or recreated by someone else (check 2, start time)"
        )
    section = client.find_section(target.section)
    if section is None:
        raise PlexServerError(f"{target.name}: no rescan, because the library {target.section} is not on the server (check 3)")
    found = {location["path"].rstrip("/") for location in section.get("Location", [])}
    if found != {folder.rstrip("/") for folder in all_folders}:
        raise PlexServerError(
            f"{target.name}: no rescan, because the folders of the library are not the folders that this run set (check 3)"
        )
    counts = read_counts(client, target.section)
    if any(now < before for now, before in zip(counts, last_counts)):
        raise PlexServerError(
            f"{target.name}: no rescan, because the counts {counts} are lower than at the last poll {last_counts} (check 4)"
        )


def rescan_short_folders(
    context: RunContext, target: Target, all_folders: list[str], counts: tuple[int, int, int], bar: Optional[tqdm],
) -> tuple[int, int, int]:
    """Scan the folders that are still short, one folder at a time, for at most --scan-rounds rounds.

    Each round stops the server, reads which tracks Plex holds, starts the server again (so that its memory
    starts again), checks that the server is the one of the run, scans each folder that lacks a track, and waits
    for the counts to settle. A scanner that the kernel kills ends its scan, and the tracks that it added stay,
    so the next round goes on from there. A round that adds no track ends the run.

    Args:
        context: The context of the run
        target: The library
        all_folders: The folders that the run set for the library
        counts: The settled counts after the scan
        bar: The progress bar of the step, or None

    Returns:
        The settled counts after the last round

    Raises:
        PlexServerError: If a check before a scan fails, or a round adds no track
    """
    expected = len(target.expected.tracks)
    poll_seconds = context.args.poll_seconds
    units = plan_scan_units(target)
    for round_number in range(1, context.args.scan_rounds + 1):
        if counts[2] >= expected:
            break
        present = stop_and_read_track_paths(context, target)
        missing = set(target.expected.tracks) - present
        start_again(context)
        short = [unit for unit in units if any(path in missing for path in unit.paths)]
        if not short:
            break
        logger.info(
            f"{target.name}: round {round_number} of {context.args.scan_rounds}: {len(missing)} track(s) missing in "
            f"{len(short)} of {len(units)} folder(s)"
        )
        check_before_rescan(context, target, all_folders, counts)
        for number, unit in enumerate(short, 1):
            folder = plex_folder(unit.folder, target.library)
            show_notice(f"{target.name}: round {round_number}, scan {number} of {len(short)}: {folder}", logger)
            context.client.scan_folder(target.section, folder)
            wait_for_scan(
                context.client, target.section, f"{target.name} ({folder})", bar=bar, poll_seconds=poll_seconds,
                count_analyzed=lambda: context.client.count_analyzed_tracks(target.section),
                quiet_poll_seconds=FOLDER_QUIET_POLL_SECONDS,
            )
        new_counts = wait_for_stable_counts(context.client, target.section, target.name, bar=bar, poll_seconds=poll_seconds)
        if new_counts[2] <= counts[2]:
            raise PlexServerError(f"{target.name}: the rescan added no track ({new_counts[2]} of {expected} tracks)")
        counts = new_counts
    return counts


def stop_when_short(context: RunContext, target: Target, counts: tuple[int, int, int], rounds_allowed: int) -> None:
    """Stop the run with an error when Plex holds fewer tracks than the catalog (no missing track is accepted).

    The test server is stopped to read the paths that Plex holds. The missing tracks go to their own file.

    Args:
        context: The context of the run
        target: The library
        counts: The settled counts
        rounds_allowed: The number of extra rounds that --scan-rounds allowed (for the message)

    Raises:
        PlexServerError: If a track is missing
    """
    expected = len(target.expected.tracks)
    if counts[2] >= expected:
        return
    present = stop_and_read_track_paths(context, target)
    context.state["server_stopped"] = True
    missing = sorted(set(target.expected.tracks) - present)
    missing_set = set(missing)
    file = write_missing_tracks_file([(path, "not in Plex; in the catalog") for path in missing], context.args.output_dir)
    folders = []
    for unit in plan_scan_units(target):
        if any(path in missing_set for path in unit.paths):
            folders.append(unit.folder or "(library folder)")
    shown = ", ".join(folders[:SHORT_FOLDERS_SHOWN]) + (f" and {len(folders) - SHORT_FOLDERS_SHOWN} more" if len(folders) > SHORT_FOLDERS_SHOWN else "")
    raise PlexServerError(
        f"{target.name}: Plex found {counts[2]} of {expected} tracks ({len(missing)} missing) after at most {rounds_allowed} extra round(s). "
        f"The missing tracks are in {file}. Folders that lack tracks: {shown}"
    )


def plan_unit_folders(target: Target, all_folders: list[str], max_tracks: int = SCAN_BATCH_TRACKS) -> list[str]:
    """Give the folders that the first scan adds one at a time, in the order of the scan.

    A scan of the whole library runs in one scanner process, and the process grows by about 25 MiB for each 1,000
    tracks (tested), so that a library of 224,344 tracks would need about 6 GB. A scan of one folder is a new
    process that starts at 46 MiB. The units are the folders of plan_scan_units (at most SCAN_BATCH_TRACKS tracks
    each). A folder is scanned after the folders below it, so that its scan finds them done. The tracks that lie
    directly in the library folder are scanned when the folders of the library are set at the end.

    Args:
        target: The library
        all_folders: The folders of the library at the end (the library folders and the extra folders)
        max_tracks: The most tracks of one unit (SCAN_BATCH_TRACKS)

    Returns:
        The absolute folders. An empty list when the library is one unit (the whole library folder), or when a unit
        does not lie below a folder of the library, and the library is then scanned in one piece. The extra folders
        are units only when the library folder is cut into units too.
    """
    try:
        units = [unit.folder for unit in plan_scan_units(target, max_tracks) if unit.folder]
        extras = [relative_folder(folder, target.library) for folder in target.extra_folders]
    except ValueError:
        # An extra folder that is not below the library folder (check_extra_folders stops the run for this earlier).
        return []
    if not any(not any(is_below(unit, extra) for extra in extras) for unit in units):
        # The library folder is one unit. Only the extra folders (if any) are separate, and they are set at the end.
        return []
    folders = sorted(
        {plex_folder(folder, target.library) for folder in units}, key=lambda folder: (-folder.count("/"), folder)
    )
    roots = [root.rstrip("/") for root in all_folders]
    if not all(any(folder == root or folder.startswith(root + "/") for root in roots) for folder in folders):
        return []
    return folders


def keep_outer_folders(folders: list[str]) -> list[str]:
    """Drop every folder that lies below another folder of the list (a library does not hold a folder twice).

    Args:
        folders: Absolute folders

    Returns:
        The folders that lie below no other folder of the list, in the order of the list
    """
    return [
        folder for folder in folders
        if not any(other != folder and folder.startswith(other.rstrip("/") + "/") for other in folders)
    ]


def scan_library(context: RunContext, target: Target, folders: list[str]) -> tuple[int, int, int]:
    """Set the folders of the library, with the extra folders, and wait for the scan (one numbered step).

    A library of more than SCAN_BATCH_TRACKS tracks is scanned in units (plan_unit_folders): the folders are added
    one at a time, and each is scanned and waited for before the next. Then the folders of the library are set to
    the real folders, which scans what the units did not hold (the tracks that lie directly in the library folder).
    The bar of the step counts the tracks of the whole library. The analysis of a unit is a note at the end of the bar,
    and the analysis after the last unit has its own bar.
    The units keep the scanner process small, and give the same rows as one scan of the whole library, except
    that two albums of one title stay apart (tested).

    No missing track is accepted. When the scan finds fewer tracks than the catalog holds, the folders that lack
    tracks are scanned again, one folder at a time (rescan_short_folders), for at most --scan-rounds rounds. If the
    library is still short after that, the run stops and writes the missing tracks to their own file.

    Args:
        context: The context of the run
        target: The library
        folders: The folders that the library had before it was emptied

    Returns:
        The counts of artists, albums, and tracks when they have settled

    Raises:
        PlexServerError: If the library is still short after the rescans, or a check before a rescan fails
    """
    client = context.client
    poll_seconds = context.args.poll_seconds
    all_folders = folders + [folder for folder in target.extra_folders if folder not in folders]
    with step_bar(f"Scanning {target.name}", len(target.expected.tracks), "track") as bar:
        unit_folders = plan_unit_folders(target, all_folders)
        for number, folder in enumerate(unit_folders, 1):
            show_notice(f"{target.name}: scan {number} of {len(unit_folders)}: {folder}", logger)
            set_folders_and_wait(
                client, target.section, keep_outer_folders(unit_folders[:number]), target.name,
                on_poll=lambda: show_progress(bar, client.count_items(target.section, TRACK_TYPE)),
                poll_seconds=poll_seconds,
            )
            # The analysis of a unit is a note at the end of the bar (analysis_in_note). Without it the bar would start
            # again with the tracks of that unit as its total, and the step would show 100% of a small total.
            wait_for_scan(
                client, target.section, f"{target.name} ({folder})", bar=bar, poll_seconds=poll_seconds,
                count_analyzed=lambda: client.count_analyzed_tracks(target.section),
                quiet_poll_seconds=FOLDER_QUIET_POLL_SECONDS, analysis_in_note=True,
            )
        logger.info(f"{target.name}: the folders are set again ({len(all_folders)} folder(s)); the library scans")
        set_folders_and_wait(
            client, target.section, all_folders, target.name,
            on_poll=lambda: show_progress(bar, client.count_items(target.section, TRACK_TYPE)),
            poll_seconds=poll_seconds,
        )
        wait_for_scan(
            client, target.section, target.name, bar=bar, poll_seconds=poll_seconds,
            count_analyzed=lambda: client.count_analyzed_tracks(target.section),
        )
        counts = wait_for_stable_counts(client, target.section, target.name, bar=bar, poll_seconds=poll_seconds)
        if counts[2] < len(target.expected.tracks):
            logger.warning(f"{target.name}: the scan found {counts[2]} of {len(target.expected.tracks)} tracks")
            counts = rescan_short_folders(context, target, all_folders, counts, bar)
        stop_when_short(context, target, counts, context.args.scan_rounds)
        complete_bar(bar)
    return counts


def create_test_library(context: RunContext, target: Target) -> tuple[int, int, int]:
    """Make the test library from the folders of the set (with the extra folders) and wait for its scan.

    The scan is one numbered step.

    Args:
        context: The context of the run
        target: The test library. Its section id is set.

    Returns:
        The counts when they have settled
    """
    client = context.client
    poll_seconds = context.args.poll_seconds
    if any(section["title"] == target.name for section in client.list_sections()):
        raise PlexServerError(f"The test server already has a library named {target.name}")
    with step_bar(f"Scanning {target.name}", len(target.expected.tracks), "track") as bar:
        target.section = client.create_music_section(target.name, target.all_folders())
        logger.info(f"{target.name}: made as library {target.section}; it scans")
        wait_for_scan(
            client, target.section, target.name, bar=bar, poll_seconds=poll_seconds,
            count_analyzed=lambda: client.count_analyzed_tracks(target.section),
        )
        counts = wait_for_stable_counts(client, target.section, target.name, bar=bar, poll_seconds=poll_seconds)
        complete_bar(bar)
    return counts

################################################################################
### Read the library, match the tracks, and merge plain duplicates
################################################################################

def read_library(client: PlexClient, target: Target) -> lc.Snapshot:
    """Read the state of a library from the test server. This is one numbered step.

    The bar counts the items (artists, albums, and tracks) that are read by id. Their number is read first.
    It is a one-line note when the library holds no item.

    Args:
        client: The client of the test server
        target: The library

    Returns:
        The state of the library
    """
    with step_or_note(
        f"Reading {target.name}", sum(read_counts(client, target.section)), "item", "the library has no item"
    ) as bar:
        return lc.read_snapshot_from_server(
            client, target.section, target.library, progress=bar.update if bar is not None else None
        )


################################################################################
### Rename artists and albums, and merge artist rows of one name
################################################################################

def find_artist_merges(
    snapshot: lc.Snapshot, matched: lc.Matched, renames: dict[int, str]
) -> list[tuple[str, list[lc.PlexItem]]]:
    """Find the groups of artist rows that have the same name, counting the names that the renames give.

    Args:
        snapshot: The state of the library
        matched: The links between Plex rows and the catalog (the skipped rows are left out)
        renames: The names that artist rows will get: row id -> name (empty when the renames are done)

    Returns:
        The groups with more than one row, each as the name and its rows (sorted by row id, so the first row is
        the one with the lowest id)
    """
    groups: dict[str, list[lc.PlexItem]] = collections.defaultdict(list)
    for artist in snapshot.of_type(ARTIST_TYPE):
        if artist.row_id not in matched.skipped_ids:
            groups[renames.get(artist.row_id, artist.title)].append(artist)
    return [(name, rows) for name, rows in groups.items() if len(rows) > 1]


def count_rename_calls(snapshot: lc.Snapshot, matched: lc.Matched, plan: lc.RenamePlan) -> int:
    """Count the calls of the rename step: one for each rename, and one for each batch of artist rows that merge.

    Args:
        snapshot: The state of the library
        matched: The links between Plex rows and the catalog
        plan: The renames

    Returns:
        The number of calls
    """
    merges = sum(-(-(len(rows) - 1) // MERGE_BATCH) for _, rows in find_artist_merges(snapshot, matched, plan.artists))
    return plan.call_count() + merges


def rename_rows(
    context: RunContext, snapshot: lc.Snapshot, matched: lc.Matched, plan: lc.RenamePlan,
    progress: Optional[Callable[[int], None]] = None,
) -> int:
    """Rename artist rows and album rows to the names of the catalog, then merge the artist rows of one name.

    The snapshot is changed in memory, so the run reads the library once: the new titles are set, the albums of a
    merged artist row move to the surviving row (the one with the lowest id), and the merged rows are removed.
    Albums with the same title under one artist are not merged by Plex (tested): merge_plain_duplicates merges
    them afterward.

    Args:
        context: The context of the run
        snapshot: The state of the library (changed by this function)
        matched: The links between Plex rows and the catalog
        plan: The renames
        progress: A function that is called with 1 after each call (default: none)

    Returns:
        The number of artist rows that were merged into another row

    Raises:
        PlexServerError: If a merged row is still there, or the surviving row is gone
    """
    client = context.client

    def tick() -> None:
        if progress is not None:
            progress(1)

    for row_id, name in sorted(plan.artists.items()):
        client.set_item_title(row_id, name)
        logger.info(f"Renamed artist row {row_id}: {snapshot.items[row_id].title!r} -> {name!r}")
        snapshot.items[row_id].title = name
        tick()
    for row_id, title in sorted(plan.albums.items()):
        client.set_item_title(row_id, title)
        logger.info(f"Renamed album row {row_id}: {snapshot.items[row_id].title!r} -> {title!r}")
        snapshot.items[row_id].title = title
        tick()
    for row_id in plan.conflicts:
        logger.warning(f"Artist row {row_id} ({snapshot.items[row_id].title!r}): its albums call for different names, so it is not renamed")
    merged = 0
    for name, rows in find_artist_merges(snapshot, matched, {}):
        survivor, others = rows[0], rows[1:]
        for start in range(0, len(others), MERGE_BATCH):
            client.merge_items(survivor.row_id, [row.row_id for row in others[start:start + MERGE_BATCH]])
            tick()
        for row in others:
            if client.get_item(row.row_id) is not None:
                raise PlexServerError(f"After the merge the artist row {row.row_id} of {name!r} is still there")
        if client.get_item(survivor.row_id) is None:
            raise PlexServerError(f"After the merge the artist row {survivor.row_id} of {name!r} is gone")
        merged_ids = {row.row_id for row in others}
        for album in snapshot.of_type(ALBUM_TYPE):
            if album.parent_id in merged_ids:
                album.parent_id = survivor.row_id
        for row_id in merged_ids:
            del snapshot.items[row_id]
        logger.info(f"Merged {len(others)} artist row(s) of {name!r} into row {survivor.row_id}")
        merged += len(others)
    return merged


def find_plain_duplicate_groups(snapshot: lc.Snapshot, matched: lc.Matched) -> list[tuple[tuple, list[lc.PlexItem]]]:
    """Find the groups of album rows that hold only the same folder, with the same artist row and title.

    Args:
        snapshot: The state after the scan
        matched: The links between Plex rows and the catalog

    Returns:
        The groups with more than one row, each as (artist row id, title, folder) and its rows
    """
    groups: dict[tuple, list[lc.PlexItem]] = collections.defaultdict(list)
    for album in snapshot.of_type(ALBUM_TYPE):
        folders = matched.folders_of_row.get(album.row_id, set())
        if len(folders) == 1:
            groups[(album.parent_id, album.title, next(iter(folders)))].append(album)
    return [(key, rows) for key, rows in groups.items() if len(rows) > 1]


def merge_plain_duplicates(
    context: RunContext, snapshot: lc.Snapshot, matched: lc.Matched, progress: Optional[Callable[[int], None]] = None
) -> int:
    """Merge album rows that hold only the same folder into the row with the lowest id.

    Rows that hold more than one folder are left for the SQL step.

    Args:
        context: The context of the run
        snapshot: The state after the scan
        matched: The links between Plex rows and the catalog
        progress: A function that is called with 1 after each group of rows is merged (default: none)

    Returns:
        The number of album rows that were merged into another row
    """
    merged = 0
    for (artist_id, title, folder), rows in find_plain_duplicate_groups(snapshot, matched):
        survivor, others = rows[0], rows[1:]
        for start in range(0, len(others), MERGE_BATCH):
            context.client.merge_items(survivor.row_id, [row.row_id for row in others[start:start + MERGE_BATCH]])
        for row in others:
            if context.client.get_item(row.row_id) is not None:
                raise PlexServerError(f"After the merge the album row {row.row_id} of {title!r} is still there")
        if context.client.get_item(survivor.row_id) is None:
            raise PlexServerError(f"After the merge the album row {survivor.row_id} of {title!r} is gone")
        logger.info(f"Merged {len(others)} album row(s) of {title!r} ({folder}) into row {survivor.row_id}")
        merged += len(others)
        if progress is not None:
            progress(1)
    return merged

################################################################################
### The SQL step
################################################################################

@dataclass
class SqlResult:
    """What the SQL step did.

    Attributes:
        separations: The album folders that were moved to a row of their own
        deleted: The rows that were deleted
        views: The rows of metadata_item_views that were deleted, by section
    """

    separations: list[plex_sql.Separation]
    deleted: plex_sql.Deletions
    views: dict[int, int]


def run_sql_step(context: RunContext, targets: list[Target], sections: list[int]) -> SqlResult:
    """Separate every album row that holds more than one folder, then delete the play state and the orphans.

    This step runs on every run. The test server is stopped, its library and blobs databases are copied out,
    the edit is made on a second copy of each (the unchanged copies stay until the checks pass), and the
    edited files are put back. The server is started again and the client of the context is replaced.

    The SQL step shows 13 numbered steps (SQL_STEPS): stop the server, fetch the two databases (2), copy them to
    the edited files, separate album rows, delete the play state and the orphan rows, check the deletes, delete
    the orphan blobs, check the edited library database, check the edited blobs database, load the two
    edited files (2), and start the server.

    Args:
        context: The context of the run
        targets: The library of the run (one target)
        sections: The section ids of the music library that the deletes cover (music_sections)

    Returns:
        What was done

    Raises:
        ValueError: If a check of the edited files fails (the server keeps its own files)
    """
    scratch = context.scratch
    scratch.stop()
    context.state["server_stopped"] = True
    work = context.args.data_dir / WORK_FOLDER_NAME
    work.mkdir(parents=True, exist_ok=True)
    originals = {label: work / ("unchanged-" + DATABASE_FILES[label]) for label in DATABASE_FILES}
    edited = {label: work / ("edited-" + DATABASE_FILES[label]) for label in DATABASE_FILES}
    for label in DATABASE_FILES:
        scratch.fetch_database(label, originals[label])
    with step_bar("Copying to the edited files", sum(path.stat().st_size for path in originals.values()), BYTE_UNIT) as bar:
        for label in DATABASE_FILES:
            copy_file(originals[label], edited[label], progress=bar.update)
        complete_bar(bar)
    selected = {target.library: target.section for target in targets}
    music = sorted(sections)
    connection = plex_sql.open_writable_database(edited["library"])
    try:
        rows_before = plex_sql.count_rows(connection)
        repaired = plex_sql.repair_placeholder_guids(connection, sorted(selected.values()))
        context.state["repaired_guids"] = repaired
        logger.info(f"SQL step: {repaired} row(s) with a placeholder guid (local://) got their final guid")
        separations: list[plex_sql.Separation] = []
        for target in targets:
            separations.extend(plex_sql.plan_separations(connection, target.section, target.library))
        with step_or_note("Separating album rows", len(separations), "folder", "none to separate") as bar:
            plex_sql.separate_albums(connection, separations, progress=bar.update if bar is not None else None)
        views = plex_sql.count_views_by_section(connection, music)
        before = plex_sql.measure(connection, music)
        with step_bar("Deleting play state and orphan rows", plex_sql.DELETE_STATEMENTS, "statement") as bar:
            deleted = plex_sql.delete_rows(connection, music, progress=bar.update)
        with step_bar("Checking the deletes", plex_sql.DELETION_CHECKS, "check") as bar:
            problems = plex_sql.check_deletions(connection, music, before, deleted, progress=bar.update)
    finally:
        connection.close()
    orphan_blobs = plex_sql.count_orphan_blobs_in_copies(edited["blobs"], edited["library"], edited=True)
    with step_or_note("Deleting orphan blobs", orphan_blobs, "row", "none to delete") as bar:
        deleted.blobs, blob_problems = plex_sql.edit_blobs(
            edited["blobs"], edited["library"], progress=bar.update if bar is not None else None
        )
    problems.extend(blob_problems)
    expected_counts = dict(rows_before)
    for separation in separations:
        if separation.created:
            key = (separation.section, ALBUM_TYPE)
            expected_counts[key] = expected_counts.get(key, 0) + 1
    problems.extend(plex_sql.check_edited_database(edited["library"], selected, expected_counts))
    if not check_database(edited["blobs"]):
        problems.append("The blobs file failed check_database")
    if problems:
        raise ValueError("The edited databases failed their checks, and the server keeps its own files: " + "; ".join(problems))
    scratch.load_databases(edited)
    scratch.start_and_wait()
    context.client = scratch.client
    context.state["server_stopped"] = False
    for path in list(originals.values()) + list(edited.values()):
        path.unlink(missing_ok=True)
    logger.info(
        f"SQL step: {len({separation.old_row for separation in separations})} album row(s) separated "
        f"({sum(separation.created for separation in separations)} row(s) created); {deleted.total()} row(s) deleted"
    )
    return SqlResult(separations, deleted, views)

################################################################################
### The fill step and the check step
################################################################################

def record_fill(changes: list[Change], target: Target, plan: lc.FillPlan, lock_fields: bool = True) -> None:
    """Put the real numbers of the fill step into the rows of the report.

    A row of the fill is written when the count is above 0 or when the dry run wrote it. The clear rows are
    written only when the count is above 0.

    Args:
        changes: The rows of the report
        target: The library
        plan: The calls that were sent
        lock_fields: The choice of --locks (True for on)
    """
    counts = lc.fill_counts(plan)
    for name in FILL_ROWS:
        if name == unused_lock_row(lock_fields):
            continue
        known = any(change.item_type == name for change in changes)
        if counts.get(name) or known:
            set_row(changes, name, counts.get(name, 0), "api", "applied")


def fill_library(context: RunContext, target: Target, changes: list[Change]) -> None:
    """Compare the library with the catalog and send the calls for the rows that differ.

    This shows two numbered steps: the read of the library, and the calls (a bar of calls, or a one-line note
    when no call is needed).

    Args:
        context: The context of the run
        target: The library
        changes: The rows of the report (the rows of the fill step are updated)
    """
    snapshot = read_library(context.client, target)
    matched = lc.match_tracks(snapshot, target.expected)
    lock_fields = locks_are_on(context)
    plan = lc.plan_fill(snapshot, target.expected, matched, lock_fields)
    logger.info(f"{target.name}: {plan.call_count()} call(s) are needed to fill what differs from the catalog")
    with step_or_note(f"Sending the fill calls to {target.name}", plan.call_count(), "call", "no call is needed") as bar:
        sent = lc.apply_fill(
            context.client, target.section, plan, progress=bar.update if bar is not None else None
        )
    logger.info(f"{target.name}: {sent} call(s) were sent")
    record_fill(changes, target, plan, lock_fields)


def check_library(context: RunContext, target: Target) -> tuple[list[Change], lc.Snapshot]:
    """Check every standard on the server through the API.

    A second plan of the fill must find nothing to send. A call that is still needed is a finding. This shows
    two numbered steps: the read of the library, and the checks (a bar with one tick for each of the
    CHECK_PARTS checks).

    Args:
        context: The context of the run
        target: The library

    Returns:
        The rows of the report (the checks, and the rows about the tracks), and the state that was read
    """
    snapshot = read_library(context.client, target)
    findings = lc.Findings()
    with step_bar(f"Checking the standards of {target.name}", CHECK_PARTS, "check") as bar:
        matched = lc.compare_library(snapshot, target.expected, findings, progress=bar.update)
        plan = lc.plan_fill(snapshot, target.expected, matched, locks_are_on(context))
        if plan.call_count():
            findings.add("second_plan", "library", target.name, f"{plan.call_count()} call(s) still needed", "none")
        bar.update(1)
    return finding_rows(findings, context.args.output_dir), snapshot

################################################################################
### Steps of the whole run
################################################################################

def delete_test_library(context: RunContext, target: Target) -> None:
    """Delete a test library and wait until the server answers again and the library is gone.

    The server answers nothing for about three minutes after the call (tested), so the
    wait ignores the errors of the polls.

    Args:
        context: The context of the run
        target: The test library
    """
    client = context.client
    logger.info(f"{target.name}: the test library {target.section} is deleted")
    client.delete_section(target.section)
    deadline = clock() + DELETE_TIMEOUT_SECONDS
    while clock() < deadline:
        sleep(POLL_SECONDS)
        try:
            if client.find_section(target.section) is None:
                logger.info(f"{target.name}: the test library is gone")
                return
        except PlexServerError:
            continue
    raise PlexServerError(f"{target.name}: the test library {target.section} was not deleted in {DELETE_TIMEOUT_SECONDS} seconds")


def apply_changes(context: RunContext, changes: list[Change]) -> bool:
    """Run the steps of the rebuild on the test server, once for the run.

    The test server is running with the copy of the databases (the run loaded them and started the server).
    The steps: empty the library and scan it (a test library is made and scanned), read it, rename artist rows and
    album rows (and merge artist rows of one name), and merge album rows; then the SQL step; then the fill (read, send the calls) and the check (read, check the standards).
    The check of the finished databases follows after the run has stopped the server (check_finished).

    Args:
        context: The context of the run
        changes: The rows that find_changes made. The run updates them and adds the rows of the run.

    Returns:
        True if no Plex check failed
    """
    targets = build_targets(context)
    context.state["rebuild_sections"] = {}
    try:
        for target in targets:
            if target.is_test:
                create_test_library(context, target)
                if context.args.keep_test_library:
                    # The finished databases hold the kept test library, so they are checked for it.
                    context.state["rebuild_sections"][target.library] = target.section
            else:
                context.state["rebuild_sections"][target.library] = target.section
                folders_before = empty_library(context, target)
                scan_library(context, target, folders_before)
        for change in changes:
            if change.item_type.startswith("rescan_"):
                change.status = "applied"
        for target in targets:
            # Match by path, report each track without a partner, and merge plain duplicates.
            snapshot = read_library(context.client, target)
            findings = lc.Findings()
            matched = lc.match_tracks(snapshot, target.expected, findings)
            for row in finding_rows(findings, context.args.output_dir):
                set_row(changes, row.item_type, row.count, row.method, row.status, row.message)
            renames = lc.plan_renames(snapshot, matched)
            with step_or_note(
                f"Renaming artists and albums of {target.name}", count_rename_calls(snapshot, matched, renames), "call",
                "no rename is needed",
            ) as bar:
                artists_merged = rename_rows(
                    context, snapshot, matched, renames, progress=bar.update if bar is not None else None
                )
            set_row(changes, "artist_title", len(renames.artists), "api", "applied")
            set_row(changes, "album_title", len(renames.albums), "api", "applied")
            set_row(changes, "merge_artist", artists_merged, "api", "applied")
            groups = find_plain_duplicate_groups(snapshot, matched)
            with step_or_note(f"Merging album rows of {target.name}", len(groups), "group", "none to merge") as bar:
                merged = merge_plain_duplicates(
                    context, snapshot, matched, progress=bar.update if bar is not None else None
                )
            set_row(changes, "merge_album", merged, "api", "applied")
        sections = music_sections(context, targets)
        result = run_sql_step(context, targets, sections)
        separated = len({separation.old_row for separation in result.separations})
        predicted = next((change.count for change in changes if change.item_type == "separate_album"), 0)
        logger.info(f"{targets[0].name}: {predicted} album row(s) predicted to be mixed, {separated} separated")
        set_row(changes, "repair_guid", context.state.get("repaired_guids", 0), "sql", "applied")
        set_row(changes, "separate_album", separated, "sql", "applied")
        for row in deletion_rows(sections, result.deleted, result.views, "applied"):
            set_row(changes, row.item_type, row.count, row.method, row.status, row.message)
        for target in targets:
            fill_library(context, target, changes)
        failed = False
        for target in targets:
            rows, snapshot = check_library(context, target)
            for row in rows:
                set_row(changes, row.item_type, row.count, row.method, row.status, row.message)
            failed = failed or any(row.status == "failed" for row in rows)
            context.state.setdefault("rebuild_counts", {})[target.library] = tuple(
                len(snapshot.of_type(item_type)) for item_type in (ARTIST_TYPE, ALBUM_TYPE, TRACK_TYPE)
            )
        if context.args.test_set is not None and not context.args.keep_test_library:
            logger.info("check_finished is skipped: a run on a test set without --keep-test-library writes no finished databases")
            set_row(changes, "check_finished", 0, "sql", "skipped")
        return not failed
    except Exception as e:
        # The report shows where the run stopped: the first row that is still planned gets the error.
        message = redact_token(str(e) or type(e).__name__, context.scratch.token if context.scratch else None)
        logger.error(f"The run stopped: {message}")
        sort_rows(changes)
        for change in changes:
            if change.status == "planned" and not change.item_type.startswith("check_"):
                change.status = "failed"
                change.message = message
                break
        raise
    finally:
        sort_rows(changes)
        for target in targets:
            if target.is_test and target.section and not context.args.keep_test_library:
                if context.state.get("server_stopped"):
                    logger.info(f"{target.name}: the server is stopped, so the test library stays in the scratch databases, which the next run replaces")
                    continue
                try:
                    delete_test_library(context, target)
                except Exception as e:
                    logger.error(f"{target.name}: the test library could not be deleted: {e}")

################################################################################
### The check of the finished databases
################################################################################

def check_finished(context: RunContext, finished_dir: Path) -> list[Change]:
    """Check the finished databases. This shows three numbered steps: the table check of each file, and the leftovers.

    The checks of the library database: counts, rows without a parent, empty albums, triggers, no play state
    of the music, and no row that points at an item that does not exist. The check of the blobs database:
    no blob of a media stream that does not exist. Both files pass check_database.

    The counts of the section of the run (the real section, or the kept test library) are the ones that the check
    step found through the API. The counts of all other sections must be the ones of the copy that the run started
    with.

    Args:
        context: The context of the run
        finished_dir: The folder of the finished databases (the library folder)

    Returns:
        The row of the report (check_finished), applied or failed. It is also set in context.report.
    """
    sections = context.state.get("rebuild_sections", {})
    if not sections:
        return []
    expected_counts = plex_sql.count_rows(context.library_database)
    for library, section in sections.items():
        counts = context.state["rebuild_counts"][library]
        for item_type, count in zip((ARTIST_TYPE, ALBUM_TYPE, TRACK_TYPE), counts):
            expected_counts[(section, item_type)] = count
    library_path, blobs_path = finished_dir / DATABASE_FILES["library"], finished_dir / DATABASE_FILES["blobs"]
    problems = plex_sql.check_edited_database(library_path, sections, expected_counts)
    # The deletes covered the sections of the library, and the kept test library.
    music = sorted(set(context.sections) | set(sections.values()))
    with step_bar("Checking the finished databases for leftovers", plex_sql.LEFTOVER_CHECKS, "check") as bar:
        problems.extend(plex_sql.check_no_leftovers(library_path, blobs_path, music, progress=bar.update))
    if not check_database(blobs_path):
        problems.append("The blobs file failed check_database")
    if problems:
        logger.error("check_finished: " + "; ".join(problems))
    else:
        logger.info("check_finished: counts, rows without a parent, empty albums, triggers, play state, and rows without an item are right")
    row = set_row(
        context.report, "check_finished", len(problems), "sql", "failed" if problems else "applied", "; ".join(problems),
    )
    sort_rows(context.report)
    return [row]
