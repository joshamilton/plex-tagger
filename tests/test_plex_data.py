################################################################################
### test_plex_data.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_data.py: the copy step, the section ids, and relative_path.
################################################################################

import unicodedata

import pytest

from plex_data import (
    check_catalog,
    find_library_sections,
    open_catalog,
    open_library_database,
    prepare_copies,
    relative_path,
)

from conftest import build_database

################################################################################
### prepare_copies
################################################################################

def source_files(tree):
    return {
        "library": tree["source"] / "com.plexapp.plugins.library.db",
        "blobs": tree["source"] / "com.plexapp.plugins.library.blobs.db",
        "lossless_catalog": tree["catalog_source"] / "Lossless" / "catalog.db",
        "lossy_catalog": tree["catalog_source"] / "Lossy" / "catalog.db",
    }


def copy_all(tree):
    return prepare_copies(source_files(tree), tree["data"], tree["catalog"])


def test_prepare_copies_copies_the_four_databases(source_tree):
    copies = copy_all(source_tree)
    assert set(copies) == {"library", "blobs", "lossless_catalog", "lossy_catalog"}
    assert copies["library"] == source_tree["data"] / "com.plexapp.plugins.library.db"
    assert copies["lossless_catalog"] == source_tree["catalog"] / "lossless_catalog.db"
    assert copies["lossy_catalog"] == source_tree["catalog"] / "lossy_catalog.db"
    assert all(path.exists() for path in copies.values())


def test_prepare_copies_copies_every_file_every_time(source_tree, make_catalog_database):
    copy_all(source_tree)
    # A newer source with more rows replaces the working copy at the next run.
    make_catalog_database(source_tree["catalog_source"] / "Lossless" / "catalog.db", tracks=7)
    copies = copy_all(source_tree)
    connection = open_catalog(copies["lossless_catalog"])
    assert connection.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 7
    connection.close()


def test_prepare_copies_does_not_change_the_sources(source_tree):
    before = {p: p.read_bytes() for p in source_files(source_tree).values()}
    copy_all(source_tree)
    assert {p: p.read_bytes() for p in source_files(source_tree).values()} == before
    assert sorted(p.name for p in source_tree["source"].iterdir()) == sorted(
        ["com.plexapp.plugins.library.db", "com.plexapp.plugins.library.blobs.db"]
    )


@pytest.mark.parametrize("key", ["library", "blobs", "lossless_catalog", "lossy_catalog"])
def test_prepare_copies_raises_for_a_missing_source_file(source_tree, key):
    sources = source_files(source_tree)
    sources[key] = sources[key].with_name("nonexistent.db")
    with pytest.raises(FileNotFoundError):
        prepare_copies(sources, source_tree["data"], source_tree["catalog"])


def test_each_source_can_be_in_its_own_folder(source_tree, tmp_path):
    sources = source_files(source_tree)
    moved = {}
    for index, (key, path) in enumerate(sources.items()):
        target = tmp_path / f"folder{index}" / "any-name.db"
        target.parent.mkdir()
        target.write_bytes(path.read_bytes())
        moved[key] = target
    copies = prepare_copies(moved, source_tree["data"], source_tree["catalog"])
    assert copies["library"].name == "com.plexapp.plugins.library.db"
    assert copies["lossy_catalog"].name == "lossy_catalog.db"


def test_prepare_copies_raises_for_a_missing_file(source_tree):
    (source_tree["source"] / "com.plexapp.plugins.library.blobs.db").unlink()
    with pytest.raises(FileNotFoundError):
        copy_all(source_tree)


def test_a_cut_off_plex_copy_is_deleted(source_tree):
    path = source_tree["source"] / "com.plexapp.plugins.library.db"
    build_database(path, ["CREATE TABLE a (x)"], rows=2000)
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])
    with pytest.raises(ValueError):
        copy_all(source_tree)
    assert not (source_tree["data"] / "com.plexapp.plugins.library.db").exists()


def test_a_catalog_copy_is_checked(source_tree):
    # A catalog without a tracks table fails the check, is deleted, and stops the copy.
    build_database(source_tree["catalog_source"] / "Lossy" / "catalog.db", ["CREATE TABLE meta (x)"])
    with pytest.raises(ValueError):
        copy_all(source_tree)
    assert not (source_tree["catalog"] / "lossy_catalog.db").exists()


def test_check_catalog(tmp_path, make_catalog_database):
    assert check_catalog(make_catalog_database(tmp_path / "ok.db")) is True
    assert check_catalog(build_database(tmp_path / "bad.db", ["CREATE TABLE meta (x)"])) is False

################################################################################
### Read-only access
################################################################################

def test_the_working_copies_are_opened_read_only(source_tree):
    import sqlite3

    copies = copy_all(source_tree)
    connection = open_library_database(copies["library"])
    with pytest.raises(sqlite3.OperationalError):
        connection.execute("CREATE TABLE should_fail (x)")
    connection.close()


def test_open_library_database_raises_for_a_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        open_library_database(tmp_path / "missing.db")

################################################################################
### find_library_sections
################################################################################

def test_find_library_sections_matches_by_folder(source_tree):
    copies = copy_all(source_tree)
    connection = open_library_database(copies["library"])
    assert find_library_sections(connection) == {"lossless": [10], "lossy": [8]}
    connection.close()


def test_find_library_sections_does_not_use_fixed_ids(tmp_path, make_library_database):
    path = make_library_database(
        tmp_path / "other.db",
        sections=[(41, 8, "/volume1/TheLibrary/Audio/Lossless"), (42, 8, "/volume1/TheLibrary/Audio/Lossy/")],
    )
    connection = open_library_database(path)
    assert find_library_sections(connection) == {"lossless": [41], "lossy": [42]}
    connection.close()


def test_find_library_sections_ignores_other_music_folders_and_types(tmp_path, make_library_database):
    path = make_library_database(
        tmp_path / "other.db",
        sections=[
            (1, 8, "/volume1/TheLibrary/Audio/Lossless-Classical"),
            (2, 2, "/volume1/TheLibrary/Audio/Lossless"),
        ],
    )
    connection = open_library_database(path)
    assert find_library_sections(connection) == {"lossless": [], "lossy": []}
    connection.close()

################################################################################
### relative_path
################################################################################

def test_relative_path_gives_the_same_result_for_plex_and_catalog_paths():
    plex = "/volume1/TheLibrary/Audio/Lossless/Popular/Rock/Band/[1999] Album/01 - Song.flac"
    catalog = "/music/Lossless/Popular/Rock/Band/[1999] Album/01 - Song.flac"
    assert relative_path(plex, "lossless") == relative_path(catalog, "lossless")
    assert relative_path(plex, "lossless") == "Popular/Rock/Band/[1999] Album/01 - Song.flac"


def test_relative_path_gives_nfc_text_for_nfc_and_nfd_names():
    name = "Beyoncé/Café.flac"
    nfc = unicodedata.normalize("NFC", name)
    nfd = unicodedata.normalize("NFD", name)
    assert nfc != nfd
    plex = f"/volume1/TheLibrary/Audio/Lossy/{nfd}"
    catalog = f"/music/Lossy/{nfc}"
    assert relative_path(plex, "lossy") == nfc
    assert relative_path(catalog, "lossy") == nfc


def test_relative_path_raises_for_a_path_in_another_library():
    with pytest.raises(ValueError):
        relative_path("/music/Lossy/A/B.mp3", "lossless")
    with pytest.raises(ValueError):
        relative_path("/volume1/TheLibrary/Audio/Lossless-Classical/A/B.flac", "lossless")


def test_relative_path_raises_for_an_unknown_library():
    with pytest.raises(ValueError):
        relative_path("/music/Lossy/A/B.mp3", "other")


def test_a_missing_source_stops_the_run_before_any_copy(source_tree):
    sources = source_files(source_tree)
    sources["lossy_catalog"] = sources["lossy_catalog"].with_name("nonexistent.db")
    with pytest.raises(FileNotFoundError):
        prepare_copies(sources, source_tree["data"], source_tree["catalog"])
    assert not source_tree["data"].exists()
