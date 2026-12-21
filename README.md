# plex-tagger

Copyright (c) 2026, Joshua J. Hamilton  
Email: <joshamilton@gmail.com>  
URL: <https://www.linkedin.com/in/joshamilton/>  
URL: <https://github.com/joshamilton/plex-tagger>  
All rights reserved.

## Overview

A command-line utility (`src/plex_tagger.py`) for managing my Plex music library, plus related scripts used to understand the Plex database structure. This tool helps ensure that Plex's database reflects the audio file tags. The tool was written to reflect my personal idiosyncrasies, so it is probably not suitable for general use.

Before I can change a Plex database safely, I need to understand the structure of the database and the current state of my library. The repo contains a collection of ancillary scripts for that purpose. My findings are documented in `docs/plex-schema.md`.

## Installation

Mount the NAS share with the Plex data folder, by default at `/Volumes/PlexMediaServer`.

### Setup mamba

```bash
curl -L -O "https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-$(uname)-$(uname -m).sh"
bash Miniforge3-$(uname)-$(uname -m).sh
```

### Create the environment

```bash
mamba env create -f config/plex-tagger.yml
mamba activate plex-tagger
```

## Usage

### Options and Flags

`src/plex_tagger.py` is one command with no subcommands. It does not touch the production Plex server. It works on copies of the databases and on a scratch Plex server (the test server `plex-test`), and I move the result into production by hand.

Options:

- `--dir DIR` - Folder of the library, for example `/music/Lossless`. It holds the catalog (`catalog.db`). Required.

- `--library {lossless,lossy}` - Library to work on. Required.

- `--plex-library-db FILE` - Plex library database to copy. It is only read.

- `--plex-blobs-db FILE` - Plex blobs database to copy. It is only read.

- `--data-dir DIR` - Folder for the copies of the Plex databases of a dry run (default: `data/plex_db`). A live run copies the databases into the test server instead.

- `--catalog-dir DIR` - Folder for the working copy of the catalog database (default: `data/catalogs`).

- `--extra-folders-file FILE` - YAML file with the folders that Plex's own scan skips because their names start with a dot (default: `config/extra-library-folders.yml`). A folder that the library lacks is added to it.

- `--test-server-dir DIR` - Folder of the test server, the folder that holds `config/` (default: `/Volumes/docker/plex-test`). Not used with `--dry-run`.

- `--locks {on,off}` - `on` (default): lock every field that the utility sets or clears, so that a later scan or edit cannot change it. `off`: lock no field, and unlock every field that is locked, whoever locked it. It is all fields or none.

- `--dry-run` - Copy the databases to `--data-dir`, plan the repair, and write the report. Start no server and change nothing.

- `--output-dir DIR` - Folder for the report and the finished databases (default: the folder of `--dir`).

- `--log-level LEVEL` - `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL` (default: `INFO`).

- `--log-file FILE` - Log file, replaced on each run (default: `plex_tagger.log` in the folder of `--dir`).

The terminal shows a numbered progress bar for each step of a run (`Step n of N`), and the error that stops a run. The log has the details of each step.

Exit codes:

- 0 - success

- 1 - an error of the test server or of Docker, or an unexpected error

- 2 - invalid command-line arguments

- 3 - a file is missing or cannot be read or written

- 4 - invalid data, or a check of the result failed

### The steps of a run

A live run has 17 steps:

1. Stops the test server.

2. Copies the Plex library database into the stopped test server.

3. Copies the Plex blobs database into the stopped test server.

4. Copies the catalog to `--catalog-dir`.

5. Reads the catalog and the library section from the database file.

6. Scans the tracks and extra folders missing from Plex, then starts the test server. This causes Plex to begin a scan. the utility waits until the scan has ended, empties the trash when the scan marked items as deleted, and stops the server. When Plex holds every catalog track, the step does nothing.

7. Plans the Plex database repair, counts the rows to delete, and writes the plan database.

8. Repairs the Plex database with Plex SQLite, in one transaction. Then it checks that nothing outside the section changed.

9. Deletes the blobs of media streams that no longer exist.

10. Checks the library database with Plex SQLite (`PRAGMA integrity_check`).

11. Checks the blobs database with Plex SQLite (`PRAGMA integrity_check`).

12. Checks the library against the catalog before the repair (see Rules, section 5).

13. Writes the finished library database to `--output-dir`, under a temporary name that ends in `.unchecked`. The copy is read back and compared with its source by SHA-256.

14. Writes the finished blobs database the same way.

15. Starts the test server on the same files.

16. Reads the database through the API, and compares what the API serves to the database, to ensure Plex reads the database back properly.

17. Stops the test server. Only now do the finished databases get their names.

A dry run has 5 steps: it copies the two databases and the catalog to `--data-dir` , reads the catalog, and plans the repair. It writes the plan database to `--data-dir/work/`.

The run stops at the first error or at the first failed check and stops the test server.

### Report

The report is `plex_tagger_changes.csv` in `--output-dir`. For each kind of change, it reports a count of the required changes in the library of the run. The columns are:

- `item_type` - the kind of change (see below).

- `count` - the number of items or rows that the change covers.

- `method` - `sql` (repair with Plex SQLite) or `api` (call the API). It is empty for a row that only reports a problem of the files or the catalog.

- `status` - `planned` (a dry run), `applied`, or `skipped`.

The kinds of change (`item_type`) are in this order. A row is written also when its count is 0, so the reviewer sees that the kind was checked.

1. Structure:

    - `new_artist` - new artist names

    - `new_album` - new album folders

    - `merged_artist` - artists merged into another, usually because Plex had two rows for a single artist

    - `merged_album` - albums merged into another, usually because Plex had two rows for a single album

    - `move_track` - tracks that move from one album to another, usually because Plex had them as part of the wrong album

2. Values set from the catalog:

    - `artist_name` - artists whose name changes

    - `artist_genre` - artists whose genres change

    - `album_title` - albums whose title changes

    - `album_date` - albums whose year or date changes

    - `album_genre` - albums whose genres change

    - `track_title` - tracks whose title changes

    - `track_number` - tracks whose track number changes

    - `track_disc` - tracks whose disc number changes

3. Files and catalog:

    - `scan_track` - catalog tracks that Plex lacked, and scans. They are usually new tracks, or the tracks below a folder of `config/extra-library-folders.yml`, and need no action.

    - `add_folder` - extra folders added to the library

    - `missing_track` - a Plex track that the catalog does not hold

    - `skipped_track` - a catalog track that the utility cannot use (see Rules)

    - `duplicate_track` -  a file that Plex holds twice

### Workflow

1. I stop the Plex production server on the NAS, so that its databases are complete when they are copied.

2. I run `plex_tagger.py` for the Lossy library, from the production databases. It writes the finished databases to the Lossy folder.

3. I run `plex_tagger.py` for the Lossless library, from the finished databases of the Lossy run (`--plex-library-db` and `--plex-blobs-db` in the Lossy folder). Otherwise the finished databases of the second run would lack the changes of the first library, and copying them back would undo those changes.

4. Once the Lossy run has loaded both databases (step 3 of 17), I may restart the production server and use it while the utility runs. I add no content to Plex while the utility runs.

5. I read the report, and I may check the result in the web interface of the test server (it opens on the production server, so I switch to `plex-test`). The utility leaves the test server stopped. I start it with `docker --context synology start plex-test`, and stop it with `docker --context synology stop -t 60 plex-test`.

6. I stop the production server, copy the finished databases of the second run (the Lossless folder) into production, and restart it.

### Dry-run

```bash
python src/plex_tagger.py \
  --dir /music/Lossless \
  --library lossless \
  --plex-library-db "/volume1/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db" \
  --plex-blobs-db "/volume1/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db" \
  --data-dir /workspace/data/plex_db \
  --catalog-dir /workspace/data/catalogs \
  --dry-run
```

The report is `/music/Lossless/plex_tagger_changes.csv`, and the log is `/music/Lossless/plex_tagger.log`.

### Live Run

The two runs, in the container on the NAS (see Running in Docker on a Synology NAS):

```bash
# First run: the Lossy library, from the production databases.
python /workspace/src/plex_tagger.py \
    --dir "/music/Lossy" --library lossy \
    --plex-library-db "/volume1/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db" \
    --plex-blobs-db "/volume1/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db" \
    --data-dir "/workspace/data/plex_db" --catalog-dir "/workspace/data/catalogs" \
    --extra-folders-file "/workspace/config/extra-library-folders.yml" \
    --test-server-dir "/volume1/docker/plex-test" \
    --log-file "/music/Lossy/plex_tagger.log" --locks off

# Second run: the Lossless library, from the finished databases of the first run.
python /workspace/src/plex_tagger.py \
    --dir "/music/Lossless" --library lossless \
    --plex-library-db "/music/Lossy/com.plexapp.plugins.library.db" \
    --plex-blobs-db "/music/Lossy/com.plexapp.plugins.library.blobs.db" \
    --data-dir "/workspace/data/plex_db" --catalog-dir "/workspace/data/catalogs" \
    --extra-folders-file "/workspace/config/extra-library-folders.yml" \
    --test-server-dir "/volume1/docker/plex-test" \
    --log-file "/music/Lossless/plex_tagger.log" --locks off
```

When both runs are complete, I copy the finished databases of the second run, which are in the Lossless folder, into production (see the workflow above).

## Running in Docker on a Synology NAS

Plex databases on an NAS are normally reached over a network share (SMB/AFP), which is slow for a large collection. Running the tool in a container on the NAS itself, against its local disk, removes that network bottleneck.

### One-time setup

Add an entry for the NAS to your local machine's `~/.ssh/config` (key-based auth):
```
Host synology-nas
    HostName <nas-ip-or-hostname>
    User <your-nas-username>
    IdentityFile <path-to-your-ssh-key>
```

Create a Docker context on your local machine that points at the NAS over that SSH connection, and make it the active context:

```bash
docker context create synology --docker "host=ssh://synology-nas"
docker context use synology
```

Edit `docker-compose.yml` and change `PLEX_TEST_HOST` to the address of the NAS. The utility uses it as the host of the test server. When it is set, the utility runs `docker` with no `--context`, because Docker in the container is the Docker of the NAS. On the Mac the variable is not set, and nothing changes.

The container runs as your NAS account, not as the user that the image defines. Plex in `plex-test` runs as that account, and it must be able to write the database files that the utility copies into the folder of the test server. Files that belong to another user fail with the mode 755, and Plex then crashes at start-up. In `.env` (copied from `.env.example`, see below), set `NAS_UID` and `NAS_GID` (default 1026 and 100) to the user id and the group id of the account that owns the files you write through the share.

The container needs to belong to a group the Synology ACL grants access to. Check the ACL on your music library folder:

```bash
synoacltool -get /path/to/your/music/library
```

Look for a `group:<name>:allow:...rwx...` entry and note that group's gid. Copy `.env.example` to `.env` and set `MUSIC_GID` to it. This adds the container to that group, so it can read and write the mounted library.

The container needs two more groups, because the Synology ACL decides what a process may read and write, not the file mode. Check the ACL of the Plex folders and of the folder of the test server in the same way, and set the other two ids:
- `ADMIN_GID` (default 101, the group `administrators`) - the only group with full access to the Plex folders and to the folder of the test server.
- `DOCKER_GID` (default 65539, the group `docker`) - the owner group of the Docker socket, `/var/run/docker.sock`.

The container mounts these paths of the NAS:
- `/volume1/PlexMediaServer` (read only, at the same path) - the production Plex databases.
- `/volume1/TheLibrary/Audio` at `/music` - the libraries `/music/Lossless` and `/music/Lossy`, with their catalogs. The report, the log, and the finished databases of a run go to the library folder.
- `/volume1/docker/plex-test` (at the same path) - the folder of the test server. Give it with `--test-server-dir`.
- `/var/run/docker.sock` - control of the container `plex-test`.

### Deploy from your local machine

```bash
./deploy.sh
```

This builds the image on the NAS's Docker daemon from your local machine's current checkout, and (re)starts the container. Re-run it after any code change you want reflected on the NAS.

### Connect VS Code (Attach to Running Container)
Open the Command Palette and run "Dev Containers: Attach to Running Container...", then select `plex-tagger`.

### Run the tool

From a terminal in the attached VS Code window, run the tool against `/music` and the mounted Plex folder. The working folder is `/workspace`. The commands of the two live runs are in Usage (Live Run).

I keep the two live runs in `monthly_plex.sh`, next to `monthly_music.sh` on the music share. It runs Lossy first, then Lossless from the finished Lossy databases, and stops at the first failure. Start it in the terminal of the attached window, after `monthly_music.sh`:

```bash
/music/monthly_plex.sh
```

### Stopping
```bash
docker --context synology compose down
docker context use default
```

## Rules

This utility ensures that every track, album, and artist in the Plex music libraries `Lossless` and `Lossy` follows my tagging standards (described in the `music-tagger` repo). The standards have two levels, and use eight tags:
  - Track-level standards are enforced via tags in the audio files, `music-tagger --catalog` records them in a catalog database for each library
  - Album-level standards are enforced via on-disk file and folder structure. `music-tagger --standardize` organizes the disk structure to comply with the album-level standards.
  - Each FLAC or MP3 file has up to eight tags: `ARTIST`, `ALBUMARTIST`, `ALBUM`, `TITLE`, `TRACKNUMBER`, `DISCNUMBER`, `DATE`, `GENRE`

Plex maps these tags to tracks, albums, and/or artists.

The utility skips a track that lacks a four-digit `DATE`, an `ARTIST` tag, or the path `Super-Genre/Genre/Artist/[Grouping]/[YYYY] Album[/Disc N]/NN - Title`. It changes nothing for a skipped track, and for an album or artist that holds skipped tracks only. The report lists each skipped track (`skipped_track`).

### 1. Track-level tags

Track-level standards are enforced via the tags in the audio files. `music-tagger --catalog` records them in the catalog of each library, and the catalog is the source of truth for Plex. Plex stores these tags on each track. The utility sets each one from the catalog, and with `--locks on` it locks it, so that a later scan or edit cannot change it:
  - `Title`, from `TITLE`.
  - `Sort Title`, from `TITLE`. Plex makes its own sort title, which drops a leading article and changes accents. The utility sets it to the title.
  - `Track`, from `TRACKNUMBER`.
  - `Disc`, from `DISCNUMBER`. The scan sometimes writes a disc number into a track that has none, so the utility sets the disc on a track where it differs, and clears it on a track without a disc number.
  - `Artist`, from `ARTIST`. It may hold several names, joined with `; `, and Plex keeps the whole joined text.
  - `Originally Available` and `Year`, both from `DATE`, as January 1 of that year. `DATE` may differ between the tracks of an album, so each track gets its own.
  - `Genre`, from `GENRE`.

A track shows an `Album` and an `Album Artist` too. Plex does not store them on the track: it shows them from the album row and the artist row above it.

The standards allow no value in the other tags that Plex stores on a track. The utility empties each of them:
  
  `Audience Rating`, `Background`, `Banner`, `Clear Logo`, `Collection`, `Content Rating`, `Country`, `Format`, `Label`, `Mood`, `Poster`, `Rating`, `Similar`, `Square Art`, `Studio`, `Style`, `Subformat`, `Summary`, `Tagline`, `Theme`, `User Rating` (every account)

### 2. Album-level tags

Album-level standards are enforced via the on-disk file and folder structure. `music-tagger --standardize` organizes the folders: `Super-Genre/Genre/Artist/[Grouping]/[YYYY] Album`. An album folder holds the audio files, or two or more `Disc N` folders that themselves hold audio files. The utility reads the path to find the album folder, the artist folder, and the genre folder. Plex has no field for the super-genre or the grouping.

Plex builds an album row from the tracks that share an album folder. There is one row for each album folder. The name `[YYYY] ALBUM` is unique for an artist, so folders of one artist with the same `ALBUM` and different years are separate rows. Plex's own scan can put two such folders into one row, or one folder into two rows. The utility gives each album folder one row and moves the tracks into it.

Plex stores these tags on each album. The utility sets each one from the catalog, and with `--locks on` it locks it:
  - `Album`, from `ALBUM`, the same on all tracks of the album. The utility takes the `ALBUM` of the first track of the album, so `ALBUM` must be the same on all tracks of an album folder.
  - `Sort Album`, from `ALBUM`.
  - `Originally Available`, from the earliest `DATE` of its tracks (the folder year `[YYYY]`), as January 1 of that year. Plex sets `Year` with it.
  - `Genre`, from the distinct `GENRE` values of its tracks, in order of first use.

The artist row above the album gives the album its `Artist`. The other tags that Plex stores on an album must be empty. The utility empties each of them:

  `Audience Rating`, `Background`, `Banner`, `Clear Logo`, `Collection`, `Content Rating`, `Country`, `Format`, `Label`, `Mood`, `Poster`, `Rating`, `Similar`, `Square Art`, `Studio`, `Style`, `Subformat`, `Summary`, `Tagline`, `Theme`, `User Rating` (every account)

### 3. Artist-level tags

Plex builds an artist row from the albums of one artist. Plex stores these tags on each artist. The utility sets each one from the catalog, and with `--locks on` it locks it:
  - `Artist`, from `ALBUMARTIST` if the tracks have it, otherwise from `ARTIST`. It equals the name of the artist folder (music-tagger enforces this, and the utility does not read the folder name). A single-artist album has no `ALBUMARTIST`. A compilation has `ALBUMARTIST` equal to the artist folder. There is one artist row for each name.
  - `Sort Artist`, from the artist name.
  - `Genre`, from the union of the genres of its albums.

The other tags that Plex stores on an artist must be empty. The utility empties each of them:

  `Audience Rating`, `Background`, `Banner`, `Clear Logo`, `Collection`, `Content Rating`, `Country`, `Format`, `Label`, `Mood`, `Poster`, `Rating`, `Similar`, `Square Art`, `Studio`, `Style`, `Subformat`, `Summary`, `Tagline`, `Theme`, `User Rating` (every account)

### 4. How the utility works

The utility repairs the library database in place, on the test server. The section keeps its id, name, and settings, and the other sections are not touched. The steps are listed under Usage. In short:

1. It loads the input databases into the test server and reads the catalog and the rows of the library.

2. It matches each Plex track to its catalog track by the path of the file. When a catalog track has no Plex track, Plex has it scan the folder of that track (and adds the folders of `config/extra-library-folders.yml` to the section first). Folders whose names start with a dot are skipped by Plex's scanner of a whole section, so they are listed in that file (keys `lossless` and `lossy`, each a list of absolute Plex folders). When every track is already in Plex, nothing is scanned.

3. It plans the rows the library must have. Each album folder gets the existing album row that holds most of its tracks, or a new row when none is free. Each artist name gets the existing artist row that holds most of the tracks of its albums, or a new row. Every track keeps its row and moves to the album row of its folder. Every value is set from the catalog. Empty album and artist rows are deleted. A file in Plex that the catalog does not define (`missing_track`, "in Plex") stays where it is, with its album and artist rows.

4. It writes the plan into a small plan database and applies it with Plex's own SQLite program (`Plex SQLite`), in one transaction. Plex's program holds the collation and the search tokenizer of Plex, so the sorted indexes and the search index stay correct. The same transaction empties every field without a tag behind it, deletes the play history, ratings, and play queue entries of the section, deletes the rows of the deleted items, and rebuilds the sorted indexes. It then deletes the blobs whose stream is gone from the blobs database.

5. With `--locks on` it locks every field it sets or empties. With `--locks off` it unlocks every field.

    Plex stores the locks of an item in the column `user_fields`, as `lockedFields=` followed by the numbers of the locked fields, separated by `|` (for example `lockedFields=1|2|15`). An item with no lock holds an empty text. The utility knows these 29 fields, by their names in the API:

    | Field | Number |
    | --- | --- |
    | `title` | 1 |
    | `titleSort` | 2 |
    | `originalTitle` | 3 |
    | `studio` | 4 |
    | `rating` | 5 |
    | `tagline` | 6 |
    | `summary` | 7 |
    | `contentRating` | 8 |
    | `thumb` | 9 |
    | `art` | 10 |
    | `banner` | 11 |
    | `theme` | 12 |
    | `originallyAvailableAt` | 13 |
    | `year` | 14 |
    | `genre` | 15 |
    | `collection` | 16 |
    | `country` | 24 |
    | `index` | 25 |
    | `absoluteIndex` | 27 |
    | `label` | 29 |
    | `audienceRating` | 30 |
    | `clearLogo` | 36 |
    | `squareArt` | 39 |
    | `mood` | 300 |
    | `style` | 301 |
    | `format` | 302 |
    | `subformat` | 303 |
    | `similar` | 305 |
    | `parentIndex` | 1054 |

6. It checks the result and copies the two files out as the finished databases. Then it starts the test server on the same files, checks them through the API, and stops it. The finished databases get their names only when every check passed.

### 5. The checks

Every check is a `check` row of the report, with the status `passed` or `failed`. The finished databases are kept only when all of them pass. A failed check lists its first problems in the log.

1. `check_repair_scope`: right after the repair, the other sections are exactly as before, in every column (settings, folders, a hash of every row, media items, views, and item settings), and the settings of the repaired section are unchanged.

2. `check_library_file` and `check_blobs_file`: Plex's SQLite program finds no fault with the two files (`PRAGMA integrity_check`, the checks of the two search tables, and the rows of the search index against the rows of the library).

3. `check_catalog`: every artist, album, and track row of the section is compared with the catalog, field by field, by `src/library_compare.py`. No difference may remain, except the files that are in Plex and not in the catalog.

4. `check_formulas`: each guid has the form that Plex writes, each hash is the SHA-1 of its guid, and each row holds the locks of `--locks`.

5. `check_second_plan`: a new plan, made from the repaired database, changes nothing.

6. `check_leftovers`: the section holds no play history, rating, or play queue entry, and no tagging, media item, or blob is left that belongs to a deleted item.

7. `check_other_sections`: in the file that is written, the other sections are exactly as before the repair, in every column.

8. `check_server_folder`: the folder of the test server holds no write-ahead files of the databases before the finished databases are copied. Each copy is read back and compared by its SHA-256 hash.

9. `check_api`: the test server is started on the files that were written. Every artist, album, and track row of the plan is read through the API by id, 50 rows per call. Rows that hold a track the catalog does not define are not read, because the run does not change them. Five album searches find their album. The counts of artists, albums, and tracks equal the counts of the database.

10. `check_api_items`: the items read through the API hold the same values and locks as their rows in the database, which check 3 compared with the catalog.

Plex changes a few values by itself when it runs, also in other sections: for example the time `updated_at` of some rows, the child count of a collection, and its own `pv:` values in the settings of a library. Checks 1 and 7 run before the test server starts on the repaired file, so these changes never reach the finished databases. When a scan was needed (step 6), Plex ran on the file before the repair, and the changes it made then are kept and listed in the log (`changed_by_plex_during_scan`).

## Testing

There are two kinds of tests. The quick tests use fakes and run in under a minute. The full test repairs a whole library on the test server and takes 2 to 9 minutes.

### Quick tests with fakes

The tests use temporary SQLite files, a local HTTP stub, and fakes of Docker, the share, and the Plex server. They never use the NAS or a Plex server. Plex's own SQLite program is replaced by the SQLite of Python, which has no `icu_root` collation and no search tokenizer of Plex, so the tests build a library database without them. A fake does not prove the real thing, so they do not replace the full test.

```bash
mamba activate plex-tagger
pytest
```

### Full test on the test server

The full test is a normal live run (see Usage, Live Run). It reads the production databases and the catalog, and writes only to the test server, `--data-dir`, `--catalog-dir`, and `--output-dir`. The checks of Rules, section 5, compare the whole result with the catalog, so a run that ends with `Run completed successfully` in the log, and no `failed` row in the report, is the test.

To test a change without touching the finished databases of a library, give a separate `--output-dir` (for example `/workspace/data/out`), and never copy those databases into production.

To look at the result by hand:

1. Start the test server with `docker --context synology start plex-test`. It holds the repaired databases of the last run.
2. Open the Plex web app. It opens on the production server after a sign-in, so choose More in the sidebar and switch to `plex-test`. Check that the identifier in the address bar equals the `machineIdentifier` of `http://<NAS>:32402/identity`. Reload the page after each change.
3. Look at some albums: the album years, the genres of an album and of its artist, the track artists, and that each album folder has its own album.
4. Stop the test server with `docker --context synology stop -t 60 plex-test`.

## Supporting Scripts

A collection of ancillary scripts to understand the structure of the database and the current state of my library.

Features:
- Copies the Plex library and blobs databases from the NAS to a local folder. Exports the structure, writes a file for import into ERD, and exports every table as a CSV file.
- Runs SQL queries, used to determine database structure.

Processing overview:

1. `01_copy_databases.py` copies the two `.db` files from the NAS and checks the copies.
2. `02_export_structure.py` reads the copies and writes the overview, column, relationship, and files for Lucidchart import.
3. `03_export_tables.py` writes one CSV file per table.
4. `04_run_query.py` runs the SQL queries and writes the result.

### Usage

Inputs:

- The Plex databases on the NAS, in `Volume/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases`.
- After step 1, the local copies in `data/plex_db/`.

Main parameters:
- `--source-dir` - Folder with the Plex databases (step 1 only; default: the NAS path above).
- `--data-dir` - Folder with the local copies (steps 2 to 4; default: `data/plex_db`).
- `--output-dir` - Output folder (default: a folder under `results/` for each step).
- `--include-fts` - Include the full-text search tables (steps 2 and 3; default: leave them out).

Steps:

1. Copy the databases. This takes a few minutes.
2. Export the structure.
3. Export the tables.
4. Run SQL queries from `src/sql/`.

Minimal example:

```bash
mamba activate plex-tagger
python src/01_copy_databases.py
python src/02_export_structure.py
python src/03_export_tables.py
python src/04_run_query.py --sql-file src/sql/02_metadata_types.sql
```

Explicit form (all parameters shown):

```bash
python src/01_copy_databases.py \
  --source-dir "/Volumes/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases" \
  --dest-dir data/plex_db \
  --log-level INFO \
  --log-file logs/01_copy_databases.log
python src/02_export_structure.py \
  --data-dir data/plex_db \
  --output-dir results/02_structure \
  --log-level INFO \
  --log-file logs/02_export_structure.log
python src/03_export_tables.py \
  --data-dir data/plex_db \
  --output-dir results/03_tables \
  --log-level INFO \
  --log-file logs/03_export_tables.log
python src/04_run_query.py \
  --sql-file src/sql/02_metadata_types.sql \
  --database library \
  --data-dir data/plex_db \
  --output-dir results/04_queries \
  --show-rows 25 \
  --log-level INFO \
  --log-file logs/04_run_query.log
```

### Results (ignored by git)

- `data/plex_db/` - the local copies of the two databases (the library database and the blobs database). Do not edit them.
- `results/02_structure/` - for each database (`library`, `blobs`): `<db>_overview.csv`, `<db>_columns.csv`, `<db>_relationships.csv`, and `<db>_lucidchart.csv`.
- `results/03_tables/<db>/<table>.csv` - one file per table.
- `results/04_queries/<query>.csv` - the result of each query.
- `logs/` - one log file per script, replaced on each run.

The `blobs` database holds the same table definitions as the library database, but only its `blobs` table has rows. Its Lucidchart file repeats the whole schema, so use the `library` file for the diagram.

### Detailed Usage

#### 01_copy_databases.py

Copies the `.db` file of each database. Always copies the latest files and replaces the existing copies.

- `--source-dir` - Folder with the Plex databases (default: the NAS path above).
- `--dest-dir` - Folder for the copies (default: `data/plex_db`).

#### 02_export_structure.py

Writes four files for each database.

- `<db>_overview.csv` - one row per table: kind (`table`, `full-text`, `full-text shadow`), columns, rows, indexes, and bytes for the table, its indexes, and both together. The rows are sorted by size.
- `<db>_columns.csv` - one row per column: position, name, declared type, not-null flag, default, and primary key position.
- `<db>_relationships.csv` - links between tables. Plex declares almost no foreign keys, so most links are inferred from column names (`library_section_id` points to `library_sections`). The `source` column says `declared` or `inferred`. Inferred links can be wrong, for example `locatables.locatable_id`.
- `<db>_lucidchart.csv` - the file for Lucidchart (Import Data, then Entity Relationship Diagram, then Import from SQL database). It follows the sample file that the Lucid import dialog offers for the `Other` database type. The columns are engine (`custom`), database, table, column, position, type, maximum size, constraint, referenced database, referenced table, and referenced column. An empty value is written as `N`. In the import dialog, choose `Other`. A column that is both a primary key and a foreign key is written as a foreign key.

Options:
- `--data-dir`, `--output-dir`, `--log-level`, `--log-file` - as above.
- `--include-fts` - Keep the full-text search tables in the relationships and Lucidchart files (default: leave them out; they are always in the overview and columns files).

Tables that SQLite cannot read here (the full-text tables with the `collating` tokenizer, and the `spellfix` tables) are listed in the log, and their row count and column count are left empty.

#### 03_export_tables.py

Writes one CSV file per table, in batches. A BLOB value is written as `<BLOB n bytes: first 32 bytes in hex>`, and the column `<name>_kind` names the kind of data (`png`, `jpeg`, `gzip`, and so on). Floating-point numbers have at most 15 significant digits.

- `--tables` - Export only these tables (default: all tables).
- `--max-rows` - Export at most this many rows per table (default: all rows).
- `--include-fts` - Also export the full-text search tables and their shadow tables (default: skip them). 

The `spellfix` virtual tables cannot be read and are always skipped; their `_vocab` tables are exported.

#### 04_run_query.py

Runs one SQL statement from a file against one database copy. The connection is read-only and has a stand-in for the `icu_root` collation, so queries work on tables that have indexes with that collation. The stand-in ignores case but does not match the real order, so do not trust `ORDER BY` on those text columns to match Plex.

- `--sql-file` - The SQL file (required).
- `--database` - `library` or `blobs` (default: `library`).
- `--show-rows` - Rows to print in the terminal (default: 25). All rows go to the CSV file.

#### Exit codes

- 0 - success.
- 1 - unexpected error.
- 2 - invalid command-line arguments.
- 3 - file or folder not found, or a read or write error.
- 4 - invalid input data, including SQL that does not run.

## Test server

I test this utility inside a Dockerized test Plex server, `plex-test`. This section describes how to set up the test server.

### Prerequisites:
- SSH connection to the NAS
- A Docker context named `synology` for the NAS
- Access to a Plex account that owns the production server

### Set up the test server

#### 1. Create folders for the test server

On the NAS:
```bash
mkdir -p "/volume1/docker/plex-test/" # folder for the test server
mkdir -p "/volume1/docker/plex-test/config/Library/Application Support/Plex Media Server/Plug-in Support/Databases" # location of Plex databases
mkdir -p "/volume1/docker/plex-test/transcode" # Plex scratch space
```

#### 2. Copy the two production databases

On the NAS:
```bash
# library database
cp "/volume1/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db" "/volume1/docker/plex-test/config/Library/Application Support/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db"

# blobs database
cp "/volume1/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db" "/volume1/docker/plex-test/config/Library/Application Support/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db"
```

#### 3. Prepare the compose file

`config/plex-test-compose-template.yaml` is a template. Create a copy of it, `config/plex-test-compose.yaml`. In the copy, replace every placeholder with your own value, and change nothing else. Replace the whole placeholder, including the angle brackets: `<uid>` becomes `1000`, not `<1000>`. Do not commit your values (`config/plex-test-compose.yaml` is `.gitignored`).

On the NAS:
```bash
id # your user id and group id, for <uid> and <gid>. Plex runs as this user
curl -s http://localhost:32400/identity # the version="..." value in the answer, for <plex-version>
netstat -ltn # the TCP ports in use on the NAS. Choose a port that is not listed, for <test-port>
```

On the Mac:
```bash
printf '%s\n' "SELECT root_path FROM section_locations;" > music-folders.sql # save the question (a SQL query) in a file
python src/04_run_query.py --sql-file music-folders.sql --output-dir music-folders # ask it of the database copy. The folders of all libraries are printed. Use the music ones
```

Add or remove a music folder line to match your music libraries. The other placeholders are `<time-zone>`, the time zone name of the NAS (for example `America/Los_Angeles`), and `<nas-address>`, the address of the NAS.

#### 4. Claim the server and start it

A claim token links the server to your Plex account. It works once and expires after about 4 minutes. Copy it from https://www.plex.tv/claim, then run the command on the Mac as one line, with `TOKEN` replaced. The prefix reaches only this command. On a line of its own, it is not passed on, and the server starts unclaimed.

On the Mac:
```bash
PLEX_CLAIM=TOKEN docker --context synology compose -f config/plex-test-compose.yaml up -d # pulls the image, creates the container, and starts it
```

On the NAS:
```bash
curl -s http://localhost:<test-port>/identity # after about 40 seconds: claimed="1" and a machineIdentifier that is not production's. "Maintenance" at first is normal
```

If `claimed` stays `0`, the token did not arrive. Repeat the claim with a new token.

The messages `chown: missing operand after 'plex:plex'` and `libusb_init failed`, and `403` errors from plex.tv in the first minutes, can be ignored.

If the start fails with `address already in use`, another program holds port <test-port> (`netstat -ltn` on the NAS).

#### 5. Sign in with the browser

Open `http://<nas-address>:<test-port>/web` and sign in with your Plex account. Do the following:

- `Name` tab: 
  - Give your server a friendly name: `plex-test`
  - Deselect `Allow me to access my media outside my home`

- `Media Library` tab:
  - Do not Add or Delete any libraries

- `Finish` tab:
  - Do not click 'Get Plex Apps'

Click 'Done'

#### 6. Read the token of the test server (You do this by hand)

The Plex API needs the token of the test server. Keep it only in a variable of this terminal. Never print it.

On the NAS:
```bash
PLEX_TEST_TOKEN="$(sed -n 's/.*PlexOnlineToken="\([^"]*\)".*/\1/p' "/volume1/docker/plex-test/config/Library/Application Support/Plex Media Server/Preferences.xml")" # token of the test server
```

Run the commands of the next steps that use `$PLEX_TEST_TOKEN` in this terminal.

#### 7. Prevent Plex from changing its own database

The music folders are read-only. These settings stop Plex from changing its own database, so every change on the test server comes from a call made by the utility.

On the NAS. Replace <test-port> with the actual port number:
```bash
# Set each value on the test server (port <test-port>, never 32400, which is production)
for kv in \
  allowMediaDeletion=0 \
  autoEmptyTrash=0 \
  ButlerTaskBackupDatabase=0 \
  ButlerTaskOptimizeDatabase=0 \
  ButlerTaskCleanOldBundles=0 \
  ButlerTaskCleanOldCacheFiles=0 \
  ButlerTaskRefreshLocalMedia=0 \
  ButlerTaskUpgradeMediaAnalysis=0 \
  ButlerTaskRefreshPeriodicMetadata=0 \
  ButlerTaskDeepMediaAnalysis=0 \
  ButlerTaskGarbageCollectBlobs=0 \
  ButlerTaskRefreshEpgGuides=0 \
  GenerateIntroMarkerBehavior=never \
  GenerateCreditsMarkerBehavior=never \
  GenerateAdMarkerBehavior=never \
  GenerateChapterThumbBehavior=never \
  LoudnessAnalysisBehavior=never \
  MusicAnalysisBehavior=never
do
  echo "$kv -> $(curl -s -o /dev/null -w '%{http_code}' -X PUT -H "X-Plex-Token: $PLEX_TEST_TOKEN" "http://localhost:<test-port>/:/prefs?$kv")"
done
```

Confirm each line ends in 200

### Using the test server

To make a test library from real music files on this server, see "Test on live files" under Testing.

#### Make a pristine copy

The pristine copy is the test server as it is right after setup, with the production library contents and the settings of step 7. Make it once, right after step 7, before any test.

Use it to start over from the original library: to repeat a test, to test the next rule on the original data, or to recover a broken test server. "Stop, start, back up, and reset" below shows how to reset to it.

Stop the server first, because a copy of a running database can be broken. `-t 60` gives Plex 60 seconds to close its databases.

On the NAS:
```bash
docker stop -t 60 plex-test # stop the server cleanly
docker run --rm -v /volume1/docker/plex-test:/data busybox cp -a /data/config /data/config-pristine # copy inside a container, which keeps owners and permissions. About 90 seconds
docker start plex-test # start the server again
```

`config-pristine` holds the token of the test server, so it stays on the NAS, never in the repo.

#### Stop, start, back up, and reset

On the NAS:
```bash
docker stop -t 60 plex-test # stop the server cleanly
docker start plex-test # start the server
```

Before each test of a rule, back up the state. Change `description` to a description of the rule.

On the NAS:
```bash
docker stop -t 60 plex-test # stop the server cleanly
docker run --rm -v /volume1/docker/plex-test:/data busybox cp -a /data/config /data/config-before-rule-description # back up the config of the test server
docker start plex-test # start the server
```

To reset, replace `config/` with the pristine copy or with a backup.

On the NAS:
```bash
docker stop -t 60 plex-test # stop the server cleanly
docker run --rm -v /volume1/docker/plex-test:/data busybox sh -c 'rm -rf /data/config && cp -a /data/config-pristine /data/config' # replace config/ with the pristine copy. To return to a backup, use config-before-rule-description in place of config-pristine
docker start plex-test # start the server
```

#### Take the test server down

This deletes the test server, its data, the pristine copy, and the backups. Production, the music, and the repo are not touched.

On the NAS:
```bash
docker rm -f plex-test # remove the container
docker network rm plex-test_default # remove its network
```

In the Plex web app, remove `plex-test` (platform `Docker Container`) from https://app.plex.tv/desktop/#!/settings/devices. Otherwise the next test server appears next to the old one.

On the NAS:
```bash
docker run --rm -v /volume1/docker:/data busybox rm -rf /data/plex-test # delete the data folder of the test server. Check that the path ends in plex-test
```

## Repo structure

```text
plex-tagger/
|-- README.md
|-- .gitignore
|-- .dockerignore
|-- .env.example
|-- Dockerfile
|-- docker-compose.yml
|-- deploy.sh
|-- config/
|   |-- plex-tagger.yml
|   |-- extra-library-folders.yml
|   |-- plex-test-compose-template.yaml
|-- docs/
|   |-- plex-schema.md
|   |-- plex-access.md
|-- pytest.ini
|-- src/
|   |-- plex_tagger.py
|   |-- plex_tagger_helper.py
|   |-- plex_data.py
|   |-- plex_api.py
|   |-- plex_changes.py
|   |-- plex_sql.py
|   |-- plex_sqlite.py
|   |-- library_compare.py
|   |-- library_plan.py
|   |-- repair_library.py
|   |-- scratch_server.py
|   |-- 01_copy_databases.py
|   |-- 02_export_structure.py
|   |-- 03_export_tables.py
|   |-- 04_run_query.py
|   `-- sql/
|-- tests/
|-- data/       (local copies of the databases; ignored by git)
|-- results/    (outputs; ignored by git)
`-- logs/       (ignored by git)
```

- `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `.env.example`, and `deploy.sh` - the container on the NAS (see Running in Docker on a Synology NAS). `.env` holds the three group ids and is not committed.
- `config/` - the conda environment (`plex-tagger.yml`), the folders that the scanner skips (`extra-library-folders.yml`), and the compose template of the test server (`plex-test-compose-template.yaml`).
- `docs/` - how the Plex databases are built (`plex-schema.md`) and the ways to change them (`plex-access.md`)
- `src/` - the utility and the study scripts.
    - `plex_tagger.py` - the utility: the command line and the run.
    - `plex_tagger_helper.py` - functions shared by the utility and the study scripts: logging, the numbered progress bars, opening and copying a database, and CSV values.
    - `plex_data.py` - the catalog (its check, read-only access, and its tracks), the library section ids, the folders of `config/extra-library-folders.yml`, and the paths that link a Plex track to its catalog row.
    - `plex_api.py` - the Plex API client, the identity check of the server, and the removal of the token from the log.
    - `plex_changes.py` - the record of one row of the report, and the report.
    - `plex_sql.py` - the SQL that deletes the play state of the music and every row that points at an item that does not exist (the library and the blobs database), the counts of these rows for the dry run, and the check that none is left.
    - `plex_sqlite.py` - runs SQL with Plex's own SQLite program in a throwaway container made from the image of the test server, and the integrity checks of the two databases.
    - `library_compare.py` - what Plex must hold for each track, album, and artist (from the catalog), the state that Plex holds (from a database or from the API), and the differences.
    - `library_plan.py` - the plan of the repair (the row of each album folder and each artist name, and every value), the plan database, and the SQL that applies it and empties the fields without a tag.
    - `repair_library.py` - the steps of the run, in order: read, scan the missing tracks, plan, repair, the checks, and the copy of the finished databases.
    - `scratch_server.py` - the control of the test server: the Docker commands, the address, the stop, the load of the databases, the start and the wait, and the removal of old finished databases.
    - `01_copy_databases.py` to `04_run_query.py` - the study scripts, numbered in the order they run. They read the Plex databases to study them. The utility does not use them.
- `src/sql/` - the numbered SQL queries behind the findings.
- `tests/` and `pytest.ini` - the tests of the utility (see Testing).
- The folder of the library (`--dir`) - the report of the utility, `plex_tagger_changes.csv`, the log, `plex_tagger.log`, and the finished databases, with no subfolder. The working copies of the databases are in `data/plex_db/` and `data/catalogs/`.
