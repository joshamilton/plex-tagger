################################################################################
### test_plex_tagger_helper.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of the copy and check functions in src/plex_tagger_helper.py.
################################################################################

import pytest

from plex_tagger_helper import check_database, copy_and_check, copy_file

from conftest import build_database

################################################################################
### copy_file
################################################################################

def test_copy_file_copies_the_content_and_leaves_no_partial_file(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"abc" * 1000)
    dest = tmp_path / "out" / "copy.bin"
    copy_file(source, dest)
    assert dest.read_bytes() == source.read_bytes()
    assert not list(dest.parent.glob("*.part"))


def test_a_copy_that_stops_leaves_no_partial_file_and_keeps_the_old_copy(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"abc" * 1000)
    dest = tmp_path / "copy.bin"
    dest.write_bytes(b"old")

    def stop(size):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        copy_file(source, dest, progress=stop)
    assert dest.read_bytes() == b"old"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["copy.bin", "source.bin"]


def test_copy_file_replaces_an_existing_copy(tmp_path):
    source = tmp_path / "source.bin"
    dest = tmp_path / "copy.bin"
    dest.write_bytes(b"old")
    source.write_bytes(b"new content")
    copy_file(source, dest)
    assert dest.read_bytes() == b"new content"

################################################################################
### check_database
################################################################################

def test_check_database_passes_for_a_complete_file(tmp_path):
    path = build_database(tmp_path / "ok.db", ["CREATE TABLE a (x)", "INSERT INTO a VALUES (1)"], rows=200)
    assert check_database(path) is True


def test_check_database_fails_for_a_cut_off_file(tmp_path):
    path = build_database(tmp_path / "cut.db", ["CREATE TABLE a (x)"], rows=2000)
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])
    assert check_database(path) is False


def test_check_database_fails_for_a_file_that_is_not_a_database(tmp_path):
    path = tmp_path / "text.db"
    path.write_bytes(b"this is not a database" * 500)
    assert check_database(path) is False

################################################################################
### copy_and_check
################################################################################

def test_copy_and_check_copies_and_replaces_each_time(tmp_path):
    source = build_database(tmp_path / "src.db", ["CREATE TABLE a (x)", "INSERT INTO a VALUES (1)"])
    dest = tmp_path / "work" / "copy.db"
    copy_and_check(source, dest, check_database)
    first = dest.read_bytes()
    build_database(source, ["CREATE TABLE a (x)", "INSERT INTO a VALUES (1)", "INSERT INTO a VALUES (2)", "CREATE TABLE b (y)"])
    copy_and_check(source, dest, check_database)
    assert dest.read_bytes() == source.read_bytes()
    assert dest.read_bytes() != first


def test_copy_and_check_raises_for_a_missing_source(tmp_path):
    with pytest.raises(FileNotFoundError):
        copy_and_check(tmp_path / "missing.db", tmp_path / "copy.db", check_database)


def test_copy_and_check_deletes_a_copy_that_fails_its_check(tmp_path):
    source = build_database(tmp_path / "src.db", ["CREATE TABLE a (x)"], rows=2000)
    data = source.read_bytes()
    source.write_bytes(data[: len(data) // 2])
    dest = tmp_path / "copy.db"
    with pytest.raises(ValueError):
        copy_and_check(source, dest, check_database)
    assert not dest.exists()
