#!/usr/bin/env python
################################################################################
### repair_library.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### The steps of a run. A run loads the newest databases into the stopped test
### server, scans only the tracks that Plex lacks, plans the repair of the music
### library from the catalog, and writes it in one transaction with the SQLite of
### Plex (library_plan.py, plex_sql.py, plex_sqlite.py). Then it checks the
### databases with the SQLite of Plex and against the catalog, writes the
### finished databases, starts the server on the same files to read every row
### through the API, and stops it. A dry run copies the databases, plans the repair, and writes the
### report. It starts no server and changes nothing.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import csv
import hashlib
import logging
import sqlite3
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

# Local imports
import library_compare as lc
import library_plan as lp
import plex_sql
import plex_sqlite
from plex_api import ALBUM_TYPE, ARTIST_TYPE, TRACK_TYPE, PlexClient, PlexServerError
from plex_changes import Change
from plex_data import (
    check_catalog,
    check_extra_folders,
    find_library_sections,
    is_below,
    open_catalog,
    plex_folder,
    read_catalog_tracks,
    read_extra_folders,
    relative_folder,
)
from plex_tagger_helper import (
    BYTE_UNIT,
    CATALOG_FILE_NAME,
    CHUNK_BYTES,
    DATABASE_FILES,
    complete_bar,
    copy_and_check,
    copy_file,
    step_bar,
    step_note,
)
from scratch_server import ScratchServer, remove_finished_databases

################################################################################
### Constants
################################################################################

DEFAULT_EXTRA_FOLDERS_FILE = Path("config") / "extra-library-folders.yml"
# The folder below the folder of the test server that holds the plan database.
WORK_FOLDER_NAME = "work"
PLAN_FILE_NAME = "plan.db"
MISSING_TRACKS_FILE_NAME = "plex_tagger_missing_tracks.csv"
MISSING_TRACKS_SHOWN = 20

# The number of steps of a run (every bar and every one-line note is one step).
DRY_RUN_STEPS = 5  # copy the two databases and the catalog, read, plan
LIVE_RUN_STEPS = 17  # see run_live

# The seconds between two updates of the bar of a step that waits for work in another process.
TICK_SECONDS = 2
# The scan step. A scan of the whole Lossless library (224,344 tracks) that finds 118 new tracks takes 5.5 minutes.
SCAN_FIRST_WAIT_SECONDS = 10
SCAN_POLL_SECONDS = 15
SCAN_QUIET_POLLS = 3
SCAN_TIMEOUT_SECONDS = 6 * 3600
# After the scan flag is off, the wait for the missing tracks ends when no track was added for this long.
SCAN_STALL_SECONDS = 5 * 60
# More folders than this are not scanned one at a time: the whole library is scanned once.
SCAN_FOLDERS_MAX = 50
# The API check reads every row of the plan by id, this many rows per call, and shows at most this many problems.
API_BATCH_SIZE = 50
CHECK_PROBLEMS_SHOWN = 100
API_SEARCHES = 5

# What the tests replace: the pause and the clock.
sleep = time.sleep
clock = time.monotonic

# The columns of library_sections that Plex changes by itself (times). The other columns are the settings.
SECTION_TIME_COLUMNS = {"created_at", "updated_at", "scanned_at", "changed_at", "content_changed_at"}
# The suffix of a finished database that is written and not yet checked through the API. The run gives it its final
# name only when every check has passed.
UNCHECKED_SUFFIX = ".unchecked"

logger = logging.getLogger(__name__)

################################################################################
### The state of a run
################################################################################

@dataclass
class Run:
    """What the steps of one run share.

    Attributes:
        library: "lossless" or "lossy"
        lock_fields: True with --locks on
        dry_run: True with --dry-run
        output_dir: The folder of the report and the finished databases
        library_file: The library database that the run reads and repairs (the copy in the test server, or the
            working copy of a dry run)
        blobs_file: The blobs database that the run reads and repairs
        catalog_file: The working copy of the catalog
        extra_folders: The extra folders of the library (absolute Plex folders, from the config file)
        scratch: The test server (None in a dry run)
        runner: How to run the SQLite of Plex (None in a dry run)
        section: The Plex section id of the library
        folders: The folders of the section (absolute Plex folders)
        expected: The values that the catalog calls for
        snapshot: The rows of the section, as last read
        columns: The columns of metadata_items, in order
        language: The language of the section
        next_id: The first free row id of metadata_items
        change_stamp: The change number of the rows that the repair changes
        fingerprint: What must stay the same in the rest of the database, as read from the input
        fingerprint_before_repair: The same, as read just before the repair (after a scan, if one ran)
        plan: The plan of the repair
        summary: The counts of the plan that a human reviews (lp.RepairPlan.summary_counts)
        report: The rows of the report
    """

    library: str
    lock_fields: bool
    dry_run: bool
    output_dir: Path
    library_file: Path
    blobs_file: Path
    catalog_file: Path
    extra_folders: list[str]
    scratch: Optional[ScratchServer] = None
    runner: Optional[plex_sqlite.SqliteRunner] = None
    section: int = 0
    folders: list[str] = field(default_factory=list)
    expected: Optional[lc.Expected] = None
    snapshot: Optional[lc.Snapshot] = None
    columns: list[str] = field(default_factory=list)
    language: str = ""
    next_id: int = 0
    change_stamp: int = 0
    fingerprint: dict[str, object] = field(default_factory=dict)
    fingerprint_before_repair: dict[str, object] = field(default_factory=dict)
    plan: Optional[lp.RepairPlan] = None
    summary: dict[str, int] = field(default_factory=dict)
    report: list[Change] = field(default_factory=list)

    def status(self) -> str:
        """The status of a change of the repair: planned in a dry run, applied otherwise."""
        return "planned" if self.dry_run else "applied"

################################################################################
### Report rows
################################################################################

# The rows of the report file, in order, with their method. Every other row goes to the log only.
SUMMARY_ROWS = {
    "new_artist": "sql", "new_album": "sql", "merged_artist": "sql", "merged_album": "sql", "move_track": "sql",
    "artist_name": "sql", "artist_genre": "sql", "album_title": "sql", "album_date": "sql", "album_genre": "sql",
    "track_title": "sql", "track_number": "sql", "track_disc": "sql",
    "scan_track": "api", "add_folder": "api", "missing_track": "", "skipped_track": "", "duplicate_track": "",
}
FINDING_ROWS = ("missing_track", "skipped_track", "duplicate_track")


def summary_report(run: Run) -> list[Change]:
    """Give the rows of the report file: the kinds of SUMMARY_ROWS that the run reached, also when their count is 0.

    The counts of the plan come from run.summary. The scan and the findings come from the rows of the run. A run
    that stopped before the plan has no plan rows.
    missing_track counts only the Plex files that the catalog does not define: a catalog track that Plex lacks is
    counted by scan_track, and a live run scans it (a run stops when one is still missing after the scan).
    """
    by_name = {change.item_type: change for change in run.report}
    if run.plan is not None:
        in_plex = [
            example for example in getattr(run.plan.findings.by_kind.get("missing_track"), "examples", [])
            if example[1] == "in Plex"
        ]
        by_name["missing_track"] = Change("missing_track", len(in_plex), "", "skipped")
        if in_plex:
            logger.info(f"Plex files that the catalog does not define: {examples_message(in_plex, MISSING_TRACKS_SHOWN)}")
    rows = []
    for name, method in SUMMARY_ROWS.items():
        if name in run.summary:
            rows.append(Change(name, run.summary[name], method, run.status()))
        elif name in by_name:
            rows.append(by_name[name])
        elif run.plan is not None:
            status = "skipped" if name in FINDING_ROWS else run.status()
            rows.append(Change(name, 0, method, status))
    return rows


def add_row(run: Run, name: str, count: Optional[int], method: str, status: str, message: str = "") -> None:
    """Add one row to the report of the run, and log it."""
    run.report.append(Change(name, count, method, status, message))
    logger.info(f"Report: {name}, {count}, {method}, {status}{': ' + message[:500] if message else ''}")


def add_check_row(run: Run, name: str, problems: list[str]) -> None:
    """Add the row of one check: the number of problems, and the problems as the message."""
    # The problems go to the log only: the terminal shows the one error that stops the run, which names the check.
    for problem in problems:
        logger.warning(f"{name}: {problem}")
    add_row(run, name, len(problems), "check", "failed" if problems else "passed", " | ".join(problems[:50]))


def examples_message(examples: list[tuple[str, str, str]], shown: Optional[int] = None) -> str:
    """Write the examples of a finding as text for the report."""
    chosen = examples if shown is None else examples[:shown]
    text = " | ".join(f"{where}: {old} -> {new}" for where, old, new in chosen)
    if shown is not None and len(examples) > shown:
        text += f" | and {len(examples) - shown} more"
    return text


def write_missing_tracks_file(paths: list[str], output_dir: Path) -> Path:
    """Write the catalog tracks that Plex lacks to their own CSV file (one column, path)."""
    path = output_dir / MISSING_TRACKS_FILE_NAME
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["path"])
        writer.writerows([item] for item in paths)
    return path

################################################################################
### Work in another process, with a bar that shows the time
################################################################################

def wait_with_bar(bar, work: Callable[[], object]) -> object:
    """Run a function in a thread, and update the bar every TICK_SECONDS until it ends.

    Args:
        bar: The bar of the step
        work: The function

    Returns:
        What the function returns (an error of the function is raised here)
    """
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(work)
        while True:
            try:
                return future.result(timeout=TICK_SECONDS)
            except FutureTimeoutError:
                bar.update(0)


def run_step(description: str, work: Callable[[], object]) -> object:
    """Run a function as one numbered step whose bar shows the time used."""
    with step_bar(description) as bar:
        return wait_with_bar(bar, work)

################################################################################
### The number of steps
################################################################################

def count_steps(dry_run: bool) -> int:
    """Give N, the number of steps that a run shows."""
    return DRY_RUN_STEPS if dry_run else LIVE_RUN_STEPS

################################################################################
### Read the library and the catalog
################################################################################

def read_fingerprint(connection: sqlite3.Connection, section: int) -> dict[str, object]:
    """Read what a run must not change: the settings of every section, and the rows of every other section.

    Every column is read, except the times of library_sections. The repair does not touch library_sections, so a
    change of a time there is Plex's own (a scan sets them).

    Args:
        connection: A read-only connection to the library database
        section: The section of the run

    Returns:
        A value for each part, by name: the settings of each section, and for every other section the folders, the
        number and a hash of its rows of metadata_items, and the number of its media items, its views, and the
        settings of its items
    """
    parts: dict[str, object] = {}
    columns = [row[1] for row in connection.execute("PRAGMA table_info(library_sections)")]
    kept = [column for column in columns if column not in SECTION_TIME_COLUMNS]
    for row in connection.execute(f"SELECT {', '.join(kept)} FROM library_sections ORDER BY id"):
        values = dict(zip(kept, row))
        parts[f"section {row[0]} settings"] = repr(sorted(values.items()))
    for row_section, root_path in connection.execute(
        "SELECT library_section_id, root_path FROM section_locations WHERE library_section_id IS NOT ? ORDER BY id",
        (section,),
    ):
        parts.setdefault(f"section {row_section} folders", []).append(root_path)
    item_columns = [row[1] for row in connection.execute("PRAGMA table_info(metadata_items)")]
    read_columns = item_columns
    section_index = read_columns.index("library_section_id")
    digests: dict[object, "hashlib._Hash"] = {}
    counts: dict[object, int] = {}
    quoted = ", ".join(f'"{column}"' for column in read_columns)
    for row in connection.execute(
        f"SELECT {quoted} FROM metadata_items WHERE library_section_id IS NOT ? ORDER BY id", (section,)
    ):
        key = row[section_index]
        digests.setdefault(key, hashlib.sha256()).update(repr(row).encode("utf-8"))
        counts[key] = counts.get(key, 0) + 1
    for key in digests:
        parts[f"section {key} items"] = f"{counts[key]} rows, {digests[key].hexdigest()}"
    for key, count in connection.execute(
        "SELECT m.library_section_id, COUNT(*) FROM media_items mi JOIN metadata_items m ON m.id = mi.metadata_item_id "
        "WHERE m.library_section_id IS NOT ? GROUP BY 1", (section,)
    ):
        parts[f"section {key} media items"] = count
    for key, count in connection.execute(
        "SELECT library_section_id, COUNT(*) FROM metadata_item_views WHERE library_section_id IS NOT ? GROUP BY 1",
        (section,),
    ):
        parts[f"section {key} views"] = count
    for key, count in connection.execute(
        "SELECT m.library_section_id, COUNT(*) FROM metadata_item_settings s JOIN metadata_items m ON m.guid = s.guid "
        "WHERE m.library_section_id IS NOT ? GROUP BY 1", (section,)
    ):
        parts[f"section {key} item settings"] = count
    return parts


def read_fingerprint_of_file(path: Path, section: int) -> dict[str, object]:
    """Read the fingerprint of a library database file (read_fingerprint)."""
    connection = plex_sql.open_read_only(path)
    try:
        return read_fingerprint(connection, section)
    finally:
        connection.close()


def compare_fingerprints(before: dict[str, object], after: dict[str, object]) -> list[str]:
    """Name every part of the fingerprint that differs."""
    return [
        f"{name} changed" for name in sorted(set(before) | set(after)) if before.get(name) != after.get(name)
    ]


def read_library(run: Run, progress: Optional[Callable[[int], None]] = None) -> sqlite3.Connection:
    """Read the section of the run from the library database: its folders, its rows, and the numbers of the repair.

    Args:
        run: The run. section, folders, snapshot, columns, language, next_id, and change_stamp are set.
        progress: A function that is called with 1 after the rows are read (default: none)

    Returns:
        The read-only connection, still open (the caller closes it)

    Raises:
        ValueError: If the library has no music section, or more than one
    """
    connection = plex_sql.open_read_only(run.library_file)
    sections = find_library_sections(connection)[run.library]
    if len(sections) != 1:
        connection.close()
        raise ValueError(
            f"The {run.library} library has {len(sections)} music sections in the Plex database, and a run works on exactly one"
        )
    run.section = sections[0]
    run.folders = [
        unicodedata.normalize("NFC", row[0]).rstrip("/")
        for row in connection.execute(
            "SELECT root_path FROM section_locations WHERE library_section_id = ? ORDER BY id", (run.section,)
        )
    ]
    run.snapshot = lc.read_snapshot_from_database(connection, run.section, run.library)
    if progress is not None:
        progress(1)
    run.columns = [row[1] for row in connection.execute("PRAGMA table_info(metadata_items)")]
    run.language = connection.execute("SELECT language FROM library_sections WHERE id = ?", (run.section,)).fetchone()[0]
    sequence = connection.execute("SELECT seq FROM sqlite_sequence WHERE name = 'metadata_items'").fetchone()
    highest = connection.execute("SELECT MAX(id), MAX(changed_at) FROM metadata_items").fetchone()
    run.next_id = max(sequence[0] if sequence else 0, highest[0] or 0) + 1
    run.change_stamp = (highest[1] or 0) + 1
    logger.info(
        f"The {run.library} library is section {run.section}, folders {run.folders}, language {run.language}, "
        f"{len(run.snapshot.items)} rows; next row id {run.next_id}, change number {run.change_stamp}"
    )
    return connection


def read_inputs(run: Run) -> None:
    """Read the catalog and the library database (one numbered step).

    Raises:
        ValueError: If the library has not exactly one section, or an extra folder is wrong
    """
    with step_bar("Reading the catalog and the library", 3, "part") as bar:
        catalog = open_catalog(run.catalog_file)
        try:
            tracks = read_catalog_tracks(catalog, run.library)
        finally:
            catalog.close()
        check_extra_folders(run.extra_folders, run.library, tracks)
        run.expected = lc.build_expected(run.library, tracks)
        logger.info(
            f"The catalog holds {len(run.expected.tracks)} tracks, {len(run.expected.albums)} albums, and "
            f"{len(run.expected.artists)} artists; {len(run.expected.skipped)} tracks are skipped"
        )
        bar.update(1)
        connection = read_library(run, bar.update)
        try:
            run.fingerprint = read_fingerprint(connection, run.section)
            run.fingerprint_before_repair = run.fingerprint
        finally:
            connection.close()
        bar.update(1)

################################################################################
### The scan step: scan only what Plex lacks
################################################################################

def missing_paths(run: Run) -> list[str]:
    """Give the catalog tracks that the section does not hold, sorted."""
    held = {item.path for item in run.snapshot.of_type(TRACK_TYPE)}
    return sorted(path for path in run.expected.tracks if path not in held)


def missing_extra_folders(run: Run) -> list[str]:
    """Give the extra folders that are not folders of the section."""
    return [folder for folder in run.extra_folders if folder not in run.folders]


def folders_to_scan(run: Run, paths: list[str], added: list[str]) -> list[str]:
    """Give the folders of the missing tracks that a scan must read: the folder of each track, once.

    A track below an added extra folder is left out, because the new folder of the section is scanned.

    Args:
        run: The run
        paths: The missing tracks, below the library folder
        added: The extra folders that are added to the section

    Returns:
        The absolute Plex folders, sorted
    """
    added_relative = [relative_folder(folder, run.library) for folder in added]
    folders = {
        path.rpartition("/")[0] for path in paths if not any(is_below(path, folder) for folder in added_relative)
    }
    return sorted(plex_folder(folder, run.library) for folder in folders)


def wait_for_scan(client: PlexClient, section: int, progress: Callable[[int], None]) -> None:
    """Wait until the section shows no scan in SCAN_QUIET_POLLS polls in a row.

    Raises:
        PlexServerError: If the scan does not end within SCAN_TIMEOUT_SECONDS
    """
    deadline = clock() + SCAN_TIMEOUT_SECONDS
    sleep(SCAN_FIRST_WAIT_SECONDS)
    quiet = 0
    while quiet < SCAN_QUIET_POLLS:
        if clock() >= deadline:
            raise PlexServerError(f"The scan of section {section} did not end in {SCAN_TIMEOUT_SECONDS // 3600} hours")
        progress(0)
        quiet = 0 if client.section_is_refreshing(section) else quiet + 1
        if quiet < SCAN_QUIET_POLLS:
            sleep(SCAN_POLL_SECONDS)


def count_tracks(client: PlexClient, section: int) -> int:
    """Count the track rows of a section that are not marked as deleted, in the database of the running server."""
    return client.read_count_from_database(
        "SELECT COUNT(*) FROM metadata_items WHERE library_section_id = ? AND metadata_type = ? AND deleted_at IS NULL",
        (section, TRACK_TYPE),
    )[0][0]


def wait_for_tracks(client: PlexClient, section: int, wanted: int, progress: Callable[[int], None]) -> None:
    """Wait until the section holds the wanted number of tracks, or until no track was added for SCAN_STALL_SECONDS.

    Plex can turn off the scan flag of a section while it still adds the last tracks of a scan (seen on the folder
    of 118 tracks of the Lossless library: the last 10 came after the flag was off). The run checks afterward that
    no catalog track is missing, so a stalled wait ends here and that check names the tracks.

    Args:
        client: The client of the running test server
        section: The Plex section id
        wanted: The number of tracks the section must hold
        progress: Called at each poll, to keep the progress bar alive

    Raises:
        PlexServerError: If the tracks do not arrive within SCAN_TIMEOUT_SECONDS
    """
    deadline = clock() + SCAN_TIMEOUT_SECONDS
    last_count, last_change = None, clock()
    while True:
        count = count_tracks(client, section)
        if count >= wanted:
            return
        if count != last_count:
            logger.info(f"Section {section} holds {count} of {wanted} tracks; waiting for the scan to add the rest")
            last_count, last_change = count, clock()
        elif clock() - last_change >= SCAN_STALL_SECONDS:
            logger.info(f"Section {section} added no track in {SCAN_STALL_SECONDS} s; it holds {count} of {wanted}")
            return
        if clock() >= deadline:
            raise PlexServerError(f"The tracks of section {section} did not arrive in {SCAN_TIMEOUT_SECONDS // 3600} hours")
        progress(0)
        sleep(SCAN_POLL_SECONDS)


def scan_missing(run: Run) -> None:
    """Scan the tracks that Plex lacks, and add the extra folders that the section lacks (one numbered step).

    The step does nothing when the section holds every catalog track and has every extra folder. Otherwise it
    starts the test server, adds the extra folders to the section (Plex scans them), scans the folder of each
    other missing track (or the whole section, when there are more than SCAN_FOLDERS_MAX folders), waits until
    the scan ends and the missing tracks have arrived, empties the trash of the section when the scan marked items
    as deleted, and stops the server. Then it reads the section again.

    Raises:
        ValueError: If a catalog track is still missing after the scan (its path is in MISSING_TRACKS_FILE_NAME)
        PlexServerError: If the server fails
    """
    paths = missing_paths(run)
    added = missing_extra_folders(run)
    if not paths and not added:
        step_note("Scanning the tracks that Plex lacks", "none: Plex holds every track of the catalog")
        add_row(run, "scan_track", 0, "api", "skipped")
        return
    logger.info(f"Plex lacks {len(paths)} catalog track(s): {paths[:MISSING_TRACKS_SHOWN]}")
    if added:
        logger.info(f"The section lacks the extra folder(s) {added}")
    if run.dry_run:
        step_note("Scanning the tracks that Plex lacks", f"{len(paths)} track(s) and {len(added)} folder(s) to scan")
        add_row(run, "scan_track", len(paths), "api", "planned", examples_message([(p, "", "") for p in paths], MISSING_TRACKS_SHOWN))
        if added:
            add_row(run, "add_folder", len(added), "api", "planned", " | ".join(added))
        return
    with step_bar(f"Scanning {len(paths)} track(s) that Plex lacks") as bar:
        scratch = run.scratch
        scratch.start_container(bar.update)
        client = scratch.client
        tracks_before = count_tracks(client, run.section) if client.database_file is not None else None
        if added:
            client.set_section_folders(run.section, run.folders + added, timeout=SCAN_TIMEOUT_SECONDS)
        scan = folders_to_scan(run, paths, added)
        if len(scan) > SCAN_FOLDERS_MAX:
            logger.info(f"{len(scan)} folders hold the missing tracks, so the whole section is scanned")
            client.scan_section(run.section)
        else:
            for folder in scan:
                logger.info(f"Scanning {folder}")
                client.scan_folder(run.section, folder)
        wait_for_scan(client, run.section, bar.update)
        if tracks_before is not None:
            wait_for_tracks(client, run.section, tracks_before + len(paths), bar.update)
        deleted = client.read_count_from_database(
            "SELECT COUNT(*) FROM metadata_items WHERE library_section_id = ? AND deleted_at IS NOT NULL", (run.section,)
        )[0][0] if client.database_file is not None else 0
        if deleted:
            logger.info(f"The scan marked {deleted} item(s) as deleted; emptying the trash")
            client.empty_trash(run.section)
            wait_for_scan(client, run.section, bar.update)
        scratch.stop_container(require_clean=True, progress=bar.update)
        connection = read_library(run)
        try:
            run.fingerprint_before_repair = read_fingerprint(connection, run.section)
        finally:
            connection.close()
        # Plex itself can change other sections while it runs (docs/plex-schema.md, section 4.12). These changes
        # are kept, and listed in the report.
        changed = compare_fingerprints(run.fingerprint, run.fingerprint_before_repair)
        if changed:
            add_row(run, "changed_by_plex_during_scan", len(changed), "api", "applied", " | ".join(changed))
    still = missing_paths(run)
    add_row(run, "scan_track", len(paths) - len(still), "api", "applied")
    if added:
        add_row(run, "add_folder", len(added), "api", "applied", " | ".join(added))
    if still:
        file = write_missing_tracks_file(still, run.output_dir)
        raise ValueError(
            f"After the scan Plex still lacks {len(still)} catalog track(s), for example {still[0]} "
            f"(all of them: {file}). A run never goes on with a missing track"
        )

################################################################################
### Plan and repair
################################################################################

def plan_step(run: Run, work_dir: Path) -> Path:
    """Plan the repair, count the deletes, and write the plan database (one numbered step).

    Args:
        run: The run
        work_dir: The folder of the plan database

    Returns:
        The plan database
    """
    with step_bar("Planning the repair", 3, "part") as bar:
        run.plan = lp.plan_repair(run.snapshot, run.expected, run.language, run.next_id, run.lock_fields)
        run.summary = run.plan.summary_counts({row_id: run.snapshot.items[row_id].item_type for row_id in run.plan.deletes})
        bar.update(1)
        connection = plex_sql.open_read_only(run.library_file)
        try:
            deletions = plex_sql.count_deletions(connection, [run.section])
        finally:
            connection.close()
        deletions.blobs = plex_sql.count_orphan_blobs(run.blobs_file, run.library_file, edited=False)
        bar.update(1)
        work_dir.mkdir(parents=True, exist_ok=True)
        plan_file = work_dir / PLAN_FILE_NAME
        lp.write_plan_database(run.plan, plan_file, int(time.time()))
        complete_bar(bar)
    for name, count in run.plan.counts().items():
        if count:
            add_row(run, name, count, "sql", run.status())
    for name, count in deletions.as_rows().items():
        add_row(run, name, count, "sql", run.status())
    for kind, finding in run.plan.findings.by_kind.items():
        add_row(run, kind, finding.count, "", "skipped", examples_message(finding.examples, MISSING_TRACKS_SHOWN))
    logger.info(f"The plan: {run.plan.counts()}")
    return plan_file


def repair_statements(run: Run, plan_file: Path) -> list[str]:
    """Give every statement of the repair of the library database, in the order of the transaction."""
    now = int(time.time())
    return (
        lp.apply_statements(run.runner.container_path(plan_file), run.section, now, run.change_stamp, run.columns)
        + lp.clear_statements(run.section, now, run.change_stamp)
        + plex_sql.deletion_statements([run.section])
        # Every index that sorts with the collation of Plex is built again, so that an index that a SQLite without
        # that collation wrote (an older version of this utility did) is right again.
        + ["REINDEX icu_root"]
    )


def repair(run: Run, plan_file: Path) -> None:
    """Write the repair into the library database, then delete the blobs without a stream (two numbered steps)."""
    library_file, blobs_file = run.library_file, run.blobs_file
    statements = repair_statements(run, plan_file)

    def write_and_check_scope() -> list[str]:
        for line in plex_sqlite.run_statements(run.runner, library_file, statements):
            logger.info(f"Plex SQLite: {line}")
        return compare_fingerprints(run.fingerprint_before_repair, read_fingerprint_of_file(library_file, run.section))

    add_check_row(run, "check_repair_scope", run_step("Repairing the library database", write_and_check_scope))
    blob_lines = run_step(
        "Deleting the blobs without a stream",
        lambda: plex_sqlite.run_statements(
            run.runner, blobs_file, plex_sql.blob_statements(run.runner.container_path(library_file))
        ),
    )
    for line in blob_lines:
        logger.info(f"Plex SQLite: {line}")

################################################################################
### Checks
################################################################################

def check_api(run: Run) -> None:
    """Read every row of the plan through the API of the running server, and search for some titles (one numbered step).

    Each batch of items is compared with the rows of the database (run.snapshot, read in check_catalog_step before
    the server started on the same file), and then dropped, so the items of the whole section are never held at once.
    Rows that hold a track that the catalog does not define are not in the plan, so they are not read.
    """
    client = run.scratch.client
    ids = sorted(run.plan.rows)
    problems: list[str] = []
    item_problems: list[str] = []
    missing: list[int] = []
    with step_bar("Checking the library through the API", len(ids) + API_SEARCHES, "item") as bar:
        for start in range(0, len(ids), API_BATCH_SIZE):
            batch = ids[start:start + API_BATCH_SIZE]
            served: dict[int, lc.PlexItem] = {}
            for answer in client.read_batch_by_id(batch):
                item_type = {"artist": ARTIST_TYPE, "album": ALBUM_TYPE, "track": TRACK_TYPE}.get(answer.get("type"))
                if item_type is None:
                    continue
                item = lc.read_item_from_answer(answer, item_type, run.library)
                served[item.row_id] = item
            missing.extend(row_id for row_id in batch if row_id not in served)
            if len(item_problems) < CHECK_PROBLEMS_SHOWN:
                item_problems.extend(compare_api_items(served, run.snapshot))
            bar.update(len(batch))
        if missing:
            problems.append(f"{len(missing)} row(s) are not served by the API, for example {missing[:10]}")
        albums = [row for row in run.plan.rows.values() if row.item_type == ALBUM_TYPE]
        searched = sorted(albums, key=lambda row: row.row_id)[:: max(1, len(albums) // API_SEARCHES)][:API_SEARCHES]
        for row in searched:
            answer = client.get_container("/hubs/search", {"query": row.titles["title"], "limit": 100, "sectionId": run.section})
            found = {
                int(entry.get("ratingKey", 0))
                for hub in answer.get("Hub", []) if hub.get("type") == "album" for entry in hub.get("Metadata", [])
            }
            if row.row_id not in found:
                problems.append(f"The search for the album {row.titles['title']!r} does not find row {row.row_id}")
            bar.update(1)
        counts = {
            name: client.count_items(run.section, item_type)
            for name, item_type in (("artists", ARTIST_TYPE), ("albums", ALBUM_TYPE), ("tracks", TRACK_TYPE))
        }
    logger.info(f"The API served {len(ids) - len(missing)} of {len(ids)} rows, and shows {counts}")
    want = collect_counts(run.plan)
    for name, count in counts.items():
        if count != want[name]:
            problems.append(f"The section shows {count} {name}, and the plan calls for {want[name]}")
    add_check_row(run, "check_api", problems)
    add_check_row(run, "check_api_items", item_problems[:CHECK_PROBLEMS_SHOWN])


def collect_counts(plan: lp.RepairPlan) -> dict[str, int]:
    """Count the artists, albums, and tracks that a section holds after the repair of a plan."""
    names = {ARTIST_TYPE: "artists", ALBUM_TYPE: "albums", TRACK_TYPE: "tracks"}
    counts = {name: 0 for name in names.values()}
    for row in plan.rows.values():
        counts[names[row.item_type]] += 1
    return counts


def compare_api_items(api_items: dict[int, lc.PlexItem], snapshot: lc.Snapshot) -> list[str]:
    """Compare the items that the API served with the rows of the database.

    Args:
        api_items: The items of the API check
        snapshot: The rows of the section after the repair

    Returns:
        The problems
    """
    problems = []
    for row_id, item in sorted(api_items.items()):
        row = snapshot.items.get(row_id)
        if row is None:
            problems.append(f"row {row_id}: served by the API, not in the database")
            continue
        for name in ("item_type", "parent_id", "title", "title_sort", "index", "disc", "year", "date", "track_artist",
                     "genres", "path", "extras"):
            api_value, row_value = getattr(item, name), getattr(row, name)
            if name in ("index", "disc", "year") and item.item_type != TRACK_TYPE and name != "year":
                continue
            if api_value != row_value:
                problems.append(f"row {row_id} {name}: API {api_value!r}, database {row_value!r}")
        want_locks = {lp.LOCK_NAMES.get(code, str(code)) for code in lp.parse_locks(row.user_fields)}
        if (item.locked or set()) != want_locks:
            problems.append(f"row {row_id} locks: API {sorted(item.locked or [])}, database {sorted(want_locks)}")
    return problems


def check_databases(run: Run) -> None:
    """Check the two databases of the stopped server with the SQLite of Plex (two numbered steps)."""
    library_file, blobs_file = run.library_file, run.blobs_file
    problems = run_step(
        "Checking the library database (Plex SQLite)",
        lambda: plex_sqlite.check_library_database(run.runner, library_file),
    )
    add_check_row(run, "check_library_file", problems)
    problems = run_step(
        "Checking the blobs database (Plex SQLite)",
        lambda: plex_sqlite.check_blobs_database(run.runner, blobs_file),
    )
    add_check_row(run, "check_blobs_file", problems)


def check_formulas(run: Run) -> list[str]:
    """Check the guid, the hash, and the locks of every row of the section after the repair."""
    problems = []
    want = {
        item_type: lp.locks_text(lp.wanted_locks(item_type, run.lock_fields))
        for item_type in (ARTIST_TYPE, ALBUM_TYPE, TRACK_TYPE)
    }
    for item in run.snapshot.items.values():
        if item.row_id in run.plan.kept_rows:
            continue
        if item.hash != lp.item_hash(item.guid):
            problems.append(f"row {item.row_id}: the hash is not the sha1 of the guid")
        if item.item_type != TRACK_TYPE and item.guid != lp.ITEM_GUID.format(row_id=item.row_id, language=run.language):
            problems.append(f"row {item.row_id}: guid {item.guid}")
        if (item.user_fields or "") != want[item.item_type]:
            problems.append(f"row {item.row_id}: locks {item.user_fields!r}")
    return problems[:100]


def check_catalog_step(run: Run) -> None:
    """Check the repaired section against the catalog and the rest of the database against its state before the repair (one step).

    The parts: the comparison with the catalog (every rule), the guid, hash, and locks of every row, a second plan
    that must change nothing, the play state and rows without an item that must be gone, and the rest of the
    database (fingerprint, every column). It runs on the file that is written as the finished database, before the
    server starts on it.
    """
    with step_bar("Checking the library against the catalog", 5, "part") as bar:
        connection = read_library(run)
        try:
            after = read_fingerprint(connection, run.section)
        finally:
            connection.close()
        findings = lc.Findings()
        lc.compare_library(run.snapshot, run.expected, findings)
        problems = []
        for kind, finding in findings.by_kind.items():
            examples = finding.examples
            if kind == "missing_track":
                # A Plex track that the catalog does not hold is kept as it is (it is reported by the plan).
                examples = [example for example in examples if example[1] != "in Plex"]
                if not examples:
                    continue
            problems.append(f"{kind}: {len(examples)}: {examples_message(examples, 5)}")
        add_check_row(run, "check_catalog", problems)
        bar.update(1)
        add_check_row(run, "check_formulas", check_formulas(run))
        bar.update(1)
        second = lp.plan_repair(run.snapshot, run.expected, run.language, run.next_id, run.lock_fields)
        add_check_row(
            run, "check_second_plan",
            [] if second.is_empty() else [f"a second plan still changes {second.counts()}"],
        )
        bar.update(1)
        add_check_row(run, "check_leftovers", plex_sql.check_no_leftovers(run.library_file, run.blobs_file, [run.section]))
        bar.update(1)
        add_check_row(run, "check_other_sections", compare_fingerprints(run.fingerprint_before_repair, after))
        complete_bar(bar)

################################################################################
### Copies
################################################################################

def copy_and_hash(source: Path, dest: Path, description: str) -> None:
    """Copy a file, then read the copy again and check that it holds the same bytes (one numbered step).

    The bar counts the bytes of the copy and of the read.

    Raises:
        ValueError: If the copy differs from the source (the copy is deleted)
    """
    size = source.stat().st_size
    source_hash = hashlib.sha256()
    with step_bar(description, 2 * size, BYTE_UNIT) as bar:
        def progress(count: int) -> None:
            bar.update(count)

        temporary = dest.with_name(dest.name + ".part")
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with source.open("rb") as reader, temporary.open("wb") as writer:
                while chunk := reader.read(CHUNK_BYTES):
                    source_hash.update(chunk)
                    writer.write(chunk)
                    progress(len(chunk))
            copy_hash = hashlib.sha256()
            with temporary.open("rb") as reader:
                while chunk := reader.read(CHUNK_BYTES):
                    copy_hash.update(chunk)
                    progress(len(chunk))
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        if copy_hash.hexdigest() != source_hash.hexdigest() or source.stat().st_size != size:
            temporary.unlink(missing_ok=True)
            raise ValueError(f"The copy of {source} differs from the source, so it was deleted")
        temporary.replace(dest)
        complete_bar(bar)
    logger.info(f"{dest} written ({size:,} bytes, sha256 {source_hash.hexdigest()})")


def load_inputs(run: Run, sources: dict[str, Path], data_dir: Path, catalog_source: Path) -> None:
    """Copy the two Plex databases and the catalog (three numbered steps).

    A live run copies the databases into the stopped test server, and a dry run into the data folder.
    """
    if run.dry_run:
        for label, path in (("library", run.library_file), ("blobs", run.blobs_file)):
            copy_file(sources[label], path, description=f"Copying {DATABASE_FILES[label]}")
    else:
        run.scratch.load_databases(sources)
    for label, path in (("library", run.library_file), ("blobs", run.blobs_file)):
        if path.stat().st_size != sources[label].stat().st_size:
            raise ValueError(f"The copy {path} does not have the size of {sources[label]}")
    copy_and_check(catalog_source, run.catalog_file, check_catalog)

################################################################################
### Runs
################################################################################

def make_run(args, scratch: Optional[ScratchServer]) -> Run:
    """Make the state of a run from the arguments."""
    extra = read_extra_folders(args.extra_folders_file)[args.library]
    if scratch is None:
        library_file = args.data_dir / DATABASE_FILES["library"]
        blobs_file = args.data_dir / DATABASE_FILES["blobs"]
    else:
        library_file = scratch.database_dir / DATABASE_FILES["library"]
        blobs_file = scratch.database_dir / DATABASE_FILES["blobs"]
    return Run(
        args.library, args.locks == "on", scratch is None, args.output_dir, library_file, blobs_file,
        args.catalog_dir / CATALOG_FILE_NAME, extra, scratch,
    )


def run_dry(run: Run, args) -> None:
    """Copy the databases and the catalog, read them, and plan the repair. Nothing is changed."""
    sources = {"library": args.plex_library_db, "blobs": args.plex_blobs_db}
    load_inputs(run, sources, args.data_dir, args.dir / CATALOG_FILE_NAME)
    read_inputs(run)
    plan_step_dry(run)


def plan_step_dry(run: Run) -> None:
    """The plan step of a dry run: the plan is made and counted, and the plan database goes to the data folder."""
    paths = missing_paths(run)
    if paths or missing_extra_folders(run):
        # The plan of a library that lacks tracks is not the plan of the live run, which scans them first.
        logger.warning(f"Plex lacks {len(paths)} catalog track(s); a live run scans them before it plans")
        add_row(run, "scan_track", len(paths), "api", "planned",
                examples_message([(p, "", "") for p in paths], MISSING_TRACKS_SHOWN))
    added = missing_extra_folders(run)
    if added:
        add_row(run, "add_folder", len(added), "api", "planned", " | ".join(added))
    plan_step(run, run.library_file.parent / "work")


def run_live(run: Run, args) -> None:
    """Run every step on the test server and write the finished databases.

    The steps: stop the server, load the two databases, copy the catalog, read, scan what Plex lacks, plan, repair
    the library database, delete the blobs without a stream, check the two databases with the SQLite of Plex, check
    against the catalog, write the two finished databases under a temporary name, start the server, check through
    the API, and stop the server. The finished databases are the files as they were checked, before the server
    started on them, so they hold nothing that the test server does by itself while it runs. They get their final
    names only when every check has passed. Otherwise they are deleted, and no finished database is written.

    Raises:
        ValueError: If a check fails
    """
    scratch = run.scratch
    remove_finished_databases(run.output_dir)
    remove_unchecked_databases(run.output_dir)
    # The databases of the server are replaced next, so files that a killed server left do not matter.
    scratch.stop(require_clean=False)
    run.runner = plex_sqlite.find_runner(scratch.server_dir)
    sources = {"library": args.plex_library_db, "blobs": args.plex_blobs_db}
    load_inputs(run, sources, args.data_dir, args.dir / CATALOG_FILE_NAME)
    read_inputs(run)
    scan_missing(run)
    plan_file = plan_step(run, scratch.server_dir / WORK_FOLDER_NAME)
    repair(run, plan_file)
    check_databases(run)
    check_catalog_step(run)
    if not scratch.folder_is_clean():
        add_check_row(run, "check_server_folder", [f"files other than the two databases: {', '.join(scratch.leftover_names())}"])
    stop_if_failed(run)
    try:
        for label in ("library", "blobs"):
            name = DATABASE_FILES[label]
            copy_and_hash(scratch.database_dir / name, run.output_dir / (name + UNCHECKED_SUFFIX), f"Writing the finished {name}")
        scratch.start_and_wait()
        try:
            check_api(run)
        finally:
            # The copies are written, so the files of the server are not used again.
            scratch.stop(require_clean=False)
        stop_if_failed(run)
    except BaseException:
        remove_unchecked_databases(run.output_dir)
        raise
    for name in DATABASE_FILES.values():
        (run.output_dir / (name + UNCHECKED_SUFFIX)).replace(run.output_dir / name)
    add_row(run, "finished_databases", 2, "", "applied", str(run.output_dir))


def stop_if_failed(run: Run) -> None:
    """Stop the run if a check has failed.

    Raises:
        ValueError: If a check row of the report has the status failed
    """
    failed = [change.item_type for change in run.report if change.status == "failed"]
    if failed:
        raise ValueError(
            f"The repaired databases failed these checks: {', '.join(failed)}. No finished database is written. "
            "The problems are in the report and the log"
        )


def remove_unchecked_databases(output_dir: Path) -> None:
    """Delete the finished databases that were written and not checked through the API (a failed or stopped run)."""
    for name in DATABASE_FILES.values():
        for suffix in (UNCHECKED_SUFFIX, UNCHECKED_SUFFIX + ".part"):
            (output_dir / (name + suffix)).unlink(missing_ok=True)
