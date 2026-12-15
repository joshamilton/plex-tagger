################################################################################
### test_plex_data.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_data.py: the copy step, the section ids, and relative_path.
################################################################################

import sqlite3
import unicodedata

import pytest

from plex_data import (
    CatalogTrack,
    album_folder,
    check_catalog,
    check_extra_folders,
    find_library_sections,
    is_below,
    open_catalog,
    open_library_database,
    plex_folder,
    prepare_copies,
    read_catalog_tracks,
    read_extra_folders,
    read_test_set,
    relative_folder,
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
        "catalog": tree["dir"] / "catalog.db",
    }


def copy_all(tree):
    return prepare_copies(source_files(tree), tree["data"], tree["catalog"])


def test_prepare_copies_copies_the_three_databases(source_tree):
    copies = copy_all(source_tree)
    assert set(copies) == {"library", "blobs", "catalog"}
    assert copies["library"] == source_tree["data"] / "com.plexapp.plugins.library.db"
    assert copies["catalog"] == source_tree["catalog"] / "catalog.db"
    assert all(path.exists() for path in copies.values())


def test_prepare_copies_copies_every_file_every_time(source_tree, make_catalog_database):
    copy_all(source_tree)
    # A newer source with more rows replaces the working copy at the next run.
    make_catalog_database(source_tree["dir"] / "catalog.db", tracks=7)
    copies = copy_all(source_tree)
    connection = open_catalog(copies["catalog"])
    assert connection.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 7
    connection.close()


def test_prepare_copies_does_not_change_the_sources(source_tree):
    before = {p: p.read_bytes() for p in source_files(source_tree).values()}
    copy_all(source_tree)
    assert {p: p.read_bytes() for p in source_files(source_tree).values()} == before
    assert sorted(p.name for p in source_tree["source"].iterdir()) == sorted(
        ["com.plexapp.plugins.library.db", "com.plexapp.plugins.library.blobs.db"]
    )


@pytest.mark.parametrize("key", ["library", "blobs", "catalog"])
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
    assert copies["catalog"].name == "catalog.db"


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
    build_database(source_tree["dir"] / "catalog.db", ["CREATE TABLE meta (x)"])
    with pytest.raises(ValueError):
        copy_all(source_tree)
    assert not (source_tree["catalog"] / "catalog.db").exists()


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
    sources["catalog"] = sources["catalog"].with_name("nonexistent.db")
    with pytest.raises(FileNotFoundError):
        prepare_copies(sources, source_tree["data"], source_tree["catalog"])
    assert not source_tree["data"].exists()


################################################################################
### Folders
################################################################################

def test_a_folder_is_given_below_the_library_folder_for_plex_and_catalog_paths():
    assert relative_folder("/volume1/TheLibrary/Audio/Lossless/Jazz/Hard Bop/", "lossless") == "Jazz/Hard Bop"
    assert relative_folder("/music/Lossy/Jazz", "lossy") == "Jazz"
    assert relative_folder("/volume1/TheLibrary/Audio/Lossy", "lossy") == ""


def test_a_folder_of_another_library_is_refused():
    with pytest.raises(ValueError, match="not in the lossy library"):
        relative_folder("/volume1/TheLibrary/Audio/Lossless/Jazz", "lossy")


def test_the_plex_folder_is_the_reverse_of_the_relative_folder():
    assert plex_folder("Jazz/Hard Bop", "lossless") == "/volume1/TheLibrary/Audio/Lossless/Jazz/Hard Bop"
    assert plex_folder("", "lossy") == "/volume1/TheLibrary/Audio/Lossy"


@pytest.mark.parametrize("path, expected", [
    ("Rock/Rock/Band/[1999] Album/01 - Song.flac", "Rock/Rock/Band/[1999] Album"),
    ("Rock/Rock/Band/[1999] Album/Disc 1/01 - Song.flac", "Rock/Rock/Band/[1999] Album"),
    ("Rock/Rock/Band/[1999] Album/Disc 02/01 - Song.flac", "Rock/Rock/Band/[1999] Album"),
    ("Rock/Rock/Band/[1999] Album/Disc 1 live/01 - Song.flac", "Rock/Rock/Band/[1999] Album/Disc 1 live"),
    ("Rock/Rock/Band/[1999] Album/Discs/01 - Song.flac", "Rock/Rock/Band/[1999] Album/Discs"),
])
def test_the_album_folder_is_the_folder_of_the_file_or_the_folder_above_a_disc_folder(path, expected):
    assert album_folder(path) == expected


def test_a_path_is_below_a_folder_only_at_a_folder_boundary():
    assert is_below("Jazz/Hard Bop/Art", "Jazz/Hard Bop")
    assert is_below("Jazz/Hard Bop", "Jazz/Hard Bop")
    assert not is_below("Jazz/Hard Bopper/Art", "Jazz/Hard Bop")
    assert is_below("Jazz", "")


################################################################################
### Catalog tracks
################################################################################

def make_tracks_catalog(path, rows):
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE tracks (path TEXT, artist TEXT, album_artist TEXT, album TEXT, title TEXT, date TEXT, "
        "genre TEXT, track_number TEXT, disc_number TEXT)"
    )
    connection.executemany("INSERT INTO tracks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    connection.commit()
    connection.close()
    return path


ROWS = [
    ("/music/Lossless/Rock/Rock/B/[1999] Y/02 - Two.flac", "B", None, "Y", "Two", "1999", "Rock", "02", None),
    ("/music/Lossless/Jazz/Hard Bop/A/[1958] X/Disc 1/01 - One.flac", "A", "A", "X", "One", "1958", "Hard Bop", "01", "1"),
    ("/music/Other/Not/In/Library.flac", "A", None, "X", "One", "1958", "Hard Bop", "01", None),
]


def test_the_catalog_tracks_are_read_below_the_library_folder_and_sorted_by_path(tmp_path):
    catalog = open_catalog(make_tracks_catalog(tmp_path / "c.db", ROWS))
    tracks = read_catalog_tracks(catalog, "lossless")
    assert [track.path for track in tracks] == [
        "Jazz/Hard Bop/A/[1958] X/Disc 1/01 - One.flac", "Rock/Rock/B/[1999] Y/02 - Two.flac",
    ]
    assert tracks[0].disc_position == 1 and tracks[0].track_position == 1 and tracks[0].year == 1958
    assert tracks[0].album_folder == "Jazz/Hard Bop/A/[1958] X"
    assert tracks[1].artist_row == "B" and tracks[1].disc_number == "" and tracks[1].disc_position is None


def test_the_catalog_tracks_can_be_limited_to_folders(tmp_path):
    catalog = open_catalog(make_tracks_catalog(tmp_path / "c.db", ROWS))
    tracks = read_catalog_tracks(catalog, "lossless", ["/volume1/TheLibrary/Audio/Lossless/Jazz"])
    assert [track.artist for track in tracks] == ["A"]


def test_a_value_that_is_not_a_bare_number_or_a_year_has_no_number():
    track = CatalogTrack("a", "x", "", "y", "z", "19xx", "g", "1/2", "disc")
    assert (track.year, track.track_position, track.disc_position) == (None, None, None)


def test_catalog_text_is_nfc(tmp_path):
    nfd = unicodedata.normalize("NFD", "Béla")
    catalog = open_catalog(make_tracks_catalog(tmp_path / "c.db", [(
        "/music/Lossless/A/B/C/D/1 - x.flac", nfd, None, "Alb", "T", "2000", "G", "1", None)]))
    assert read_catalog_tracks(catalog, "lossless")[0].artist == "Béla"

################################################################################
### Config file of extra folders
################################################################################

def test_the_extra_folders_are_read_for_both_libraries(tmp_path):
    path = tmp_path / "extra.yml"
    path.write_text("lossless:\n  - /volume1/TheLibrary/Audio/Lossless/Rock/.x/\n")
    assert read_extra_folders(path) == {"lossless": ["/volume1/TheLibrary/Audio/Lossless/Rock/.x"], "lossy": []}


def test_an_empty_extra_folders_file_means_no_folders(tmp_path):
    path = tmp_path / "extra.yml"
    path.write_text("# nothing\n")
    assert read_extra_folders(path) == {"lossless": [], "lossy": []}


@pytest.mark.parametrize("content", [
    "classical:\n  - /x\n", "lossless: /x\n", "lossless:\n  - 5\n", "- a\n- b\n", "lossless: [unclosed\n",
])
def test_an_extra_folders_file_of_the_wrong_form_raises_value_error(tmp_path, content):
    path = tmp_path / "extra.yml"
    path.write_text(content)
    with pytest.raises(ValueError):
        read_extra_folders(path)


def test_a_missing_extra_folders_file_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError, match="extra-library-folders"):
        read_extra_folders(tmp_path / "extra-library-folders.yml")


def tracks_of(*paths):
    return [CatalogTrack(path, "a", "", "b", "t", "2000", "g", "1", "") for path in paths]


def test_an_extra_folder_with_a_catalog_track_below_it_passes():
    check_extra_folders(
        ["/volume1/TheLibrary/Audio/Lossless/Rock/.x"], "lossless", tracks_of("Rock/.x/A/[2000] B/1 - t.flac")
    )


@pytest.mark.parametrize("folder, message", [
    ("/volume1/TheLibrary/Audio/Lossy/Rock/.x", "not in the lossless library"),
    ("/volume1/TheLibrary/Audio/Lossless", "library folder itself"),
    ("/volume1/TheLibrary/Audio/Lossless/Rock/.y", "no track below"),
])
def test_an_extra_folder_that_is_outside_the_library_or_empty_raises_value_error(folder, message):
    with pytest.raises(ValueError, match=message):
        check_extra_folders([folder], "lossless", tracks_of("Rock/.x/A/[2000] B/1 - t.flac"))

################################################################################
### Test set
################################################################################

def write_test_set(tmp_path, content):
    path = tmp_path / "set.yml"
    path.write_text(content)
    return path


def test_a_test_set_is_read(tmp_path):
    test_set = read_test_set(write_test_set(tmp_path, (
        "name: first-set\nlibrary: lossless\nfolders:\n  - /volume1/TheLibrary/Audio/Lossless/Jazz/\n")))
    assert (test_set.name, test_set.library, test_set.folders) == (
        "first-set", "lossless", ["/volume1/TheLibrary/Audio/Lossless/Jazz"])


@pytest.mark.parametrize("content", [
    "name: a\nlibrary: lossless\n",
    "name: a b\nlibrary: lossless\nfolders: [/volume1/TheLibrary/Audio/Lossless/J]\n",
    "name: a\nlibrary: classical\nfolders: [/x]\n",
    "name: a\nlibrary: lossless\nfolders: []\n",
    "name: a\nlibrary: lossless\nfolders: [/volume1/TheLibrary/Audio/Lossy/J]\n",
    "name: a\nlibrary: lossless\nfolders: [/volume1/TheLibrary/Audio/Lossless]\n",
])
def test_a_test_set_of_the_wrong_form_raises_value_error(tmp_path, content):
    with pytest.raises(ValueError):
        read_test_set(write_test_set(tmp_path, content))


def test_a_missing_test_set_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_test_set(tmp_path / "missing.yml")
