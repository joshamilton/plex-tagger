################################################################################
### test_plex_data.py
### Copyright (c) 2026, Joshua J. Hamilton
### Tests of src/plex_data.py: the check of a catalog, the section ids, the paths,
### the catalog tracks, and the extra folders.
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
    plex_folder,
    read_catalog_tracks,
    read_extra_folders,
    relative_folder,
    relative_path,
)

from conftest import build_database


def test_check_catalog(tmp_path, make_catalog_database):
    assert check_catalog(make_catalog_database(tmp_path / "ok.db")) is True
    assert check_catalog(build_database(tmp_path / "bad.db", ["CREATE TABLE meta (x)"])) is False

################################################################################
### Read-only access
################################################################################


################################################################################
### find_library_sections
################################################################################

def test_find_library_sections_matches_by_folder(source_tree):
    connection = open_catalog(source_tree["source"] / "com.plexapp.plugins.library.db")
    assert find_library_sections(connection) == {"lossless": [10], "lossy": [8]}
    connection.close()


def test_find_library_sections_does_not_use_fixed_ids(tmp_path, make_library_database):
    path = make_library_database(
        tmp_path / "other.db",
        sections=[(41, 8, "/volume1/TheLibrary/Audio/Lossless"), (42, 8, "/volume1/TheLibrary/Audio/Lossy/")],
    )
    connection = open_catalog(path)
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
    connection = open_catalog(path)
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
