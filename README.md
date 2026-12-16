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
- `--dir DIR` - Folder of the library, for example `/Volumes/TheLibrary/Audio/Lossless`. Required.
- `--library {lossless,lossy}` - Library to work on. Required.
- `--plex-library-db FILE` - Plex library database to copy
- `--plex-blobs-db FILE` - Plex blobs database to copy 
- `--data-dir DIR` - Location for working copies of the Plex databases (default: `data/plex_db`).
- `--catalog-dir DIR` - Location for the working copy of the catalog database (default: `data/catalogs`).
- `--extra-folders-file FILE` - YAML file with the folders that Plex's own scan skips because their names start with a dot (default: `config/extra-library-folders.yml`).
- `--test-server-dir DIR` - Folder location of the test server on the NAS. Not used with `--dry-run`.
- `--locks {on,off}` - `on` (default): lock every field that the utility sets or clears, so that a later scan or edit cannot change it. `off`: lock no field, and unlock every field that is locked, whoever locked it. It is all fields or none.
- `--poll-seconds N` - A whole number of 1 or more: the seconds between two reads of the library while Plex works (default: 30). Use a large value, on a long production run
- `--scan-rounds N` - A whole number of 0 or more (default: 3). When the first scan of the library finds fewer tracks than the catalog holds, the run scans the folders that lack tracks again, one folder at a time, in at most N rounds.
- `--dry-run` - Copy the databases, write the report, and change nothing.
- `--test-set FILE` - Work on a test library that the utility makes on the test server from the folders in a YAML file (see Testing), instead of on the real library.
- `--keep-test-library` - With `--test-set`: leave the test library on the test server, so that I can look at it in the web interface. The run also writes the finished databases, which then hold the test library: I never copy them into production.
- `--output-dir DIR` - Folder for the report and the finished databases (default: the folder of `--dir`).
- `--log-level LEVEL` - `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL` (default: `INFO`).
- `--log-file FILE` - Log file, replaced on each run (default: `plex_tagger.log` in the folder of `--dir`).

With `--dry-run`, the utility copies the databases, compares them with the catalog, and writes a report. It does not start the test server and does not change any databases. The report is `plex_tagger_changes.csv` in `--output-dir`. See `Dry-run Report` section below. A dry run reads the databases that it is given. By default these are the production databases, so a dry run of the second library does not see the changes of the first.

A `live` run (without `--dry-run`) writes the same report with the real results. 

The terminal shows a numbered progress bar for each step of a run (`Step n of N`), and the log has the details of each step.

Exit codes:

- 0 - success.
- 1 - unexpected error
- 2 - invalid command-line arguments
- 3 - a file is missing or cannot be read or written
- 4 - invalid data

### Dry-run Report

For each kind of change, it reports a count of the required changes in the library of the run. The columns are:

- `item_type` - the kind of change (see below).
- `count` - the number of items or rows that the change covers. It is empty for a row that a dry run cannot predict (`artist_title`, `album_title`, `merge_artist`, `merge_album`, `track_title`, `track_number`, `track_disc`, `lock`, and `unlock`).
- `method` - `api` or `sql`. It is empty for a row that only reports a problem of the files or the catalog.
- `status` - `planned` (a dry run, or a change that was not reached), `applied`, `skipped`, or `failed`.
- `message` - actionable discrepancies between the disk and the catalog that must be fixed before a live run

The kinds of change (`item_type`) are in this order:

- `rescan_track`, `rescan_album`, `rescan_artist` - tracks, albums, and artists of the library that Plex scans again
- `artist_title`, `album_title` - artist rows and album rows that are renamed to the name or title of the catalog. A dry run cannot count them.
- `merge_artist` - artist rows that are merged into another artist row of the same name (after the renames). A dry run cannot count them.
- `merge_album` - album rows merged into another row of the same folder. A dry run cannot count them.
- `repair_guid` - artists, albums, and tracks that still had a temporary guid (`local://`), which Plex gives to a new item until its agent has updated it
- `separate_album` - album rows that hold more than one album folder and are separated. In a dry run the count is the most that a scan can mix, predicted from the catalog.
- `track_title`, `track_number`, `track_disc` - tracks whose title, track number, or disc number is set from the catalog (a track without a disc number gets no disc). A dry run cannot count them.
- `track_artist`, `track_date`, `track_genres`, `album_date`, `album_genres`, `artist_genres` - items that are set from the tags of the catalog
- `sort_title_track`, `sort_title_album`, `sort_title_artist` - items whose sort title is set to the title
- `clear_audience_rating`, `clear_collection`, `clear_content_rating`, `clear_country`, `clear_format`, `clear_label`, `clear_mood`, `clear_picture`, `clear_rating`, `clear_similar`, `clear_studio`, `clear_style`, `clear_subformat`, `clear_summary`, and `clear_tagline` - the items that hold a value that must be empty and are made empty. A row is written only when its count is above 0.
- `lock` - the items that were locked. It is written with `--locks on`. A dry run cannot count them.
- `unlock` - the items that held a locked field and were unlocked. It is written with `--locks off`. A dry run cannot count them.
- `delete_blobs`, `delete_media`, `delete_play_queue_items`, `delete_play_queues`, `delete_settings`, `delete_taggings`, and `delete_views` - the rows that the SQL step deletes
- `dot_folder`, `missing_track`, and `skipped_track` - discrepancies between the files and the catalog that the run reports and does not change. They are written only when the count is above 0. The row of `missing_track` shows the first 20 paths. All of them are in `plex_tagger_missing_tracks.csv` in `--output-dir`.
- `check_<name>` - a difference between Plex and the catalog after the changes. A row is written only when its count is above 0. A failed check fails the run.
- `check_finished` - the check of the finished databases. It is always written: `planned` in a dry run, `applied` or `failed` in a run, and `skipped` in a run with `--test-set` and without `--keep-test-library`, which writes no finished databases.

### Workflow:

1. I stop the Plex production server on the NAS. Plex must be stopped before `plex_tagger.py` is launched, so that its databases are complete when they are copied.
2. I run `plex_tagger.py` for the Lossless library, which performs these steps:
    2.1. Copies the latest databases to local working folders:
        - the Plex library database (`--plex-library-db`)
        - the Plex blobs database (`--plex-blobs-db`)
        - the music-tagger catalog of the library (`catalog.db` in the folder `--dir`)
    2.2. Compares the working copies with the catalog, to identify all items requiring changes. With `--dry-run` the run ends here: it writes the report and starts no server.
    2.3. Stops the test server, puts the copies of the databases into it, and starts the test server.
    2.4. Empties the library and has Plex scan it again. Takes hours. If the scan finds fewer tracks than the catalog holds, scans the folders that lack tracks again (see `--scan-rounds`). If tracks are still missing, the run stops and lists them in `plex_tagger_missing_tracks.csv`.
    2.5. Matches each scanned track to its catalog row.
    2.6. Renames the artist rows and album rows whose name or title differs from the catalog, merges the artist rows that then have one name, and merges album rows that hold one album folder.
    2.7. Stops the test server, and uses SQL on a copy of its databases: separates album rows that hold more than one album folder, and deletes the play state of the music and every row that points at an item that no longer exists. The step runs on every run. It puts the checked copies back and starts the test server.
    2.8. Writes every allowed tag from the catalog, and empties every other tag, through the Plex API. Stops at the first change that fails.
    2.9. Checks the library against the catalog through the API.
    2.10. Stops the test server, copies the finished databases from the test server to the output folder (the library folder), checks them, and writes the report.
3. I run `plex_tagger.py` again for the Lossy library, with the same steps. It starts from the finished databases of the first run, not from production: I give them with `--plex-library-db` and `--plex-blobs-db`. Otherwise the finished databases of the second run would lack the changes of the first library, and copying them back would undo those changes.
4. [Optional] Once step 2.1 is done, I restart the Plex production server so I can use it while `plex_tagger.py` runs: Plex can stay running while the utility runs. Do not add any content to Plex while `plex_tagger.py` runs.
5. When `plex_tagger.py` completes, I read the report, and check the result in the web interface of the test server. 
  - The web interface opens on the production server. Don't forget to switch to the `plex-test` server!
  - The utility leaves the test server stopped. I start it with `docker --context synology start plex-test`, and stop it again with `docker --context synology stop -t 60 plex-test` when I am done.
6. I stop the Plex production server again, copy the finished databases of the second run (the Lossy folder) into production, and restart the production server. The production server must be stopped when the results are copied back.

### Dry-run

```bash
python src/plex_tagger.py \
  --dir /Volumes/TheLibrary/Audio/Lossless \
  --library lossless \
  --plex-library-db "/Volumes/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db" \
  --plex-blobs-db "/Volumes/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db" \
  --data-dir data/plex_db \
  --catalog-dir data/catalogs \
  --test-server-dir /Volumes/docker/plex-test \
  --log-level INFO \
  --dry-run
```

The report is `/Volumes/TheLibrary/Audio/Lossless/plex_tagger_changes.csv`, and the log is `/Volumes/TheLibrary/Audio/Lossless/plex_tagger.log`. For the Lossy library, give `--dir /Volumes/TheLibrary/Audio/Lossy` and `--library lossy`.

After reviewing the report, stop the production Plex server (see the workflow above) and run the `live` commands below. The first run copies the databases from the production files, and writes the finished databases to the Lossless folder:

### Live Run

```bash
# First run: the Lossless library, from the production databases.
python src/plex_tagger.py \
  --dir /Volumes/TheLibrary/Audio/Lossless \
  --library lossless \
  --plex-library-db "/Volumes/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db" \
  --plex-blobs-db "/Volumes/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db" \
  --data-dir data/plex_db \
  --catalog-dir data/catalogs \
  --test-server-dir /Volumes/docker/plex-test \
  --poll-seconds 600 \
  --log-level INFO

# Second run: the Lossy library, from the finished databases of the first run.
python src/plex_tagger.py \
  --dir /Volumes/TheLibrary/Audio/Lossy \
  --library lossy \
  --plex-library-db /Volumes/TheLibrary/Audio/Lossless/com.plexapp.plugins.library.db \
  --plex-blobs-db /Volumes/TheLibrary/Audio/Lossless/com.plexapp.plugins.library.blobs.db \
  --data-dir data/plex_db \
  --catalog-dir data/catalogs \
  --test-server-dir /Volumes/docker/plex-test \
  --poll-seconds 600 \
  --log-level INFO
```

When both live runs are complete, review the updated database in the test server, and copy the finished databases of the second run, which are in the Lossy folder, back to the production server (see the workflow above).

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
From a terminal in the attached VS Code window, run the tool as usual but against `/music` and the mounted Plex folder. The working folder is `/workspace`:

```bash
python src/plex_tagger.py \
  --dir /music/Lossless \
  --library lossless \
  --plex-library-db "/volume1/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db" \
  --plex-blobs-db "/volume1/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db" \
  --test-server-dir /volume1/docker/plex-test \
  --dry-run
```

The second run is for the Lossy library. It takes `--plex-library-db` and `--plex-blobs-db` from the finished databases of the first run in `/music/Lossless/`, not from production:

```bash
python src/plex_tagger.py \
  --dir /music/Lossy \
  --library lossy \
  --plex-library-db /music/Lossless/com.plexapp.plugins.library.db \
  --plex-blobs-db /music/Lossless/com.plexapp.plugins.library.blobs.db \
  --test-server-dir /volume1/docker/plex-test \
  --poll-seconds 600
```

I keep the two live runs in `monthly_plex.sh`, next to `monthly_music.sh` on the music share. It stops at the first failure. Start it in the terminal of the attached window, after `monthly_music.sh`:

```bash
/music/monthly_plex.sh
```

With `--test` it runs both libraries on two small test sets on `plex-test`, keeps the test libraries, and writes the output to `/workspace/results/test_lossless` and `/workspace/results/test_lossy` and not to the music share. I use it after a change of the container. The finished databases of a test run hold the test libraries: I never copy them into production.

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
  - `Title`, from `TITLE`. The scan reads it, and the utility sets it on a track where it differs.
  - `Sort Title`, from `TITLE`. Plex makes its own sort title, which drops a leading article and changes accents. The utility sets it to the title.
  - `Track`, from `TRACKNUMBER`. The scan reads it, and the utility sets it on a track where it differs.
  - `Disc`, from `DISCNUMBER`. The scan reads it. The scan sometimes writes a disc number into a track that has none, so the utility sets the disc on a track where it differs, and clears it on a track without a disc number.
  - `Artist`, from `ARTIST`. It may hold several names, joined with `; `, and Plex keeps the whole joined text. The scan does not set it for every track, so the utility sets it.
  - `Originally Available` and `Year`, both from `DATE`, as January 1 of that year. `DATE` may differ between the tracks of an album, so each track gets its own.
  - `Genre`, from `GENRE`.

A track shows an `Album` and an `Album Artist` too. Plex does not store them on the track: it shows them from the album row and the artist row above it (sections 2 and 3).

The standards allow no value in the other tags that Plex stores on a track. The utility empties each of them:
  
  `Audience Rating`, `Background`, `Banner`, `Clear Logo`, `Collection`, `Content Rating`, `Country`, `Format`, `Label`, `Mood`, `Poster`, `Rating`, `Similar`, `Square Art`, `Studio`, `Style`, `Subformat`, `Summary`, `Tagline`, `Theme`, `User Rating` (every account)

### 2. Album-level tags

Album-level standards are enforced via the on-disk file and folder structure. `music-tagger --standardize` organizes the folders: `Super-Genre/Genre/Artist/[Grouping]/[YYYY] Album`. An album folder holds the audio files, or two or more `Disc N` folders that themselves hold audio files. The utility reads the path to find the album folder, the artist folder, and the genre folder. Plex has no field for the super-genre or the grouping.

Plex builds an album row from the tracks that share an album folder. There is one row for each album folder. The name `[YYYY] ALBUM` is unique for an artist, so folders of one artist with the same `ALBUM` and different years are separate rows. Plex's own scan can put two such folders into one row. The utility merges the extra rows of one folder, and separates rows that hold two folders.

Plex stores these tags on each album. The utility sets each one from the catalog, and with `--locks on` it locks it:
  - `Album`, from `ALBUM`, the same on all tracks of the album. The scan reads it, and the utility renames an album row where it differs (one call for each row). The utility takes the `ALBUM` of the first track of the album, so `ALBUM` must be the same on all tracks of an album folder.
  - `Sort Album`, from `ALBUM`.
  - `Originally Available`, from the earliest `DATE` of its tracks (the folder year `[YYYY]`), as January 1 of that year. Plex sets `Year` with it.
  - `Genre`, from the distinct `GENRE` values of its tracks, in order of first use. The utility adds the missing genres and removes the others.

The artist row above the album gives the album its `Artist`. The other tags that Plex stores on an album must be empty. The utility empties each of them:

  `Audience Rating`, `Background`, `Banner`, `Clear Logo`, `Collection`, `Content Rating`, `Country`, `Format`, `Label`, `Mood`, `Poster`, `Rating`, `Similar`, `Square Art`, `Studio`, `Style`, `Subformat`, `Summary`, `Tagline`, `Theme`, `User Rating` (every account)

### 3. Artist-level tags

Plex builds an artist row from the albums of one artist. Plex stores these tags on each artist. The utility sets each one from the catalog, and with `--locks on` it locks it:
  - `Artist`, from `ALBUMARTIST` if the tracks have it, otherwise from `ARTIST`. It equals the name of the artist folder (music-tagger enforces this, and the utility does not read the folder name). A single-artist album has no `ALBUMARTIST`. A compilation has `ALBUMARTIST` equal to the artist folder. The scan builds the row, and the utility renames a row whose name differs from the catalog (one call for each row), and then merges the rows of one name. A row whose albums call for two different names is an error: the utility renames nothing for it.
  - `Sort Artist`, from the artist name.
  - `Genre`, from the union of the genres of its albums.

The other tags that Plex stores on an artist must be empty. The utility empties each of them:

  `Audience Rating`, `Background`, `Banner`, `Clear Logo`, `Collection`, `Content Rating`, `Country`, `Format`, `Label`, `Mood`, `Poster`, `Rating`, `Similar`, `Square Art`, `Studio`, `Style`, `Subformat`, `Summary`, `Tagline`, `Theme`, `User Rating` (every account)

### 4. How the utility works

The utility works on the test server. The libraries keep their section ids, names, and settings, and the other libraries are not touched.

1. Empties the library of the run and has Plex scan it again. Everything the scan wrote is set from the catalog in the next steps. Can run multiple scans, because one scan of a very large library can end early.

2. Matches each scanned track to its catalog row by the path of the file, and reports a track or a catalog row without a partner (`missing_track`).

3. Renames the artist rows and the album rows whose name or title differs from the catalog, through the Plex API (`artist_title`, `album_title`). It then merges the artist rows that have one name into the row with the lowest id (`merge_artist`).

4. Merges album rows that hold only one album folder into the row with the lowest id.

5. Plex's scanner can sometimes put two folders of one artist with the same `ALBUM` tag into one row. No API call can undo that, I must use SQL. The utility stops the test server, gives every item that still has a temporary guid (`local://`) its final guid, moves the tracks to their own rows on a copy of the library database, checks that no two tracks of a library have the same guid, checks the copy, and starts the server on it. Nothing is changed when a check fails.

6. Fixes what the scan leaves wrong or empty, and with `--locks on` locks each field. With `--locks off` it locks nothing, and as its last calls it unlocks every field that it finds locked. The utility reads each library first and fixes only rows that differ: 
 - the title, the track number, and the disc number of each track (`TITLE`, `TRACKNUMBER`, and `DISCNUMBER`, through the Plex API in batches of 100 tracks with one value; no disc number clears the disc)
 - the year and date of each track (its own `DATE`, January 1)
 - the date of each album (the earliest `DATE` of its tracks, January 1)
 - the genres of each album and of each artist
 - the track artist of each track (its `ARTIST` tag)
 - the sort title of each artist, album, and track (the title)

Folders whose names start with a dot are skipped by the scanner. They are listed in `config/extra-library-folders.yml` (keys `lossless` and `lossy`, each a list of absolute Plex folders), and the utility adds each as a further folder of its library.

## Testing

There are two kinds of tests. The quick tests use fakes and run in under a minute. The test on live files uses real music files on the test server and takes longer.

### Quick tests with fakes

The tests use temporary SQLite files, a local HTTP stub, and fakes of Docker, the share, and the Plex server. They never use the NAS or a Plex server. A fake does not prove the real thing, so they do not replace the test on live files.

```bash
mamba activate plex-tagger
pytest
```

### Test on live files

The libraries are corrected over time, so a fixed set of folders stops being a good test once its tags and folders are right. For that reason a test set is a personal file that is not committed and that no other file names. I build a new one when I need it.

To build a test set:

1. Pick a few genre folders (or artist folders) of one library that hold the problems the run must handle. Look for: two album folders of one artist with the same `ALBUM` tag, albums with mixed `DATE` tags, albums with `DATE` 1970, multi-disc albums, multi-valued artists, and dot folders. The catalog tables hold the tags, so a query on them finds these.
2. Keep the set small. The run time grows with the number of tracks: a set of 16,000 FLAC tracks takes about an hour.
3. Write a YAML file, for example `config/my-test-set.yml`:

    ```yaml
    name: my-set
    library: lossless
    folders:
      - /volume1/TheLibrary/Audio/Lossless/Jazz/Hard Bop
      - /volume1/TheLibrary/Audio/Lossless/Metal/Heavy Metal
    ```

    - `name` becomes part of the name of the test library (`rebuild-test-my-set`).
    - `library` is `lossless` or `lossy`.
    - Each folder is the path inside the Plex container (the paths of the library on the NAS), below the library folder, with no closing slash. The utility stops with an error when a folder is outside the library or holds no catalog track.

Run it on local copies, so that nothing is read from the production folders. First run `src/01_copy_databases.py`:

```bash
python src/01_copy_databases.py \
  --source-dir "/Volumes/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases" \
  --dest-dir data/plex_db \
  --log-level INFO \
  --log-file logs/01_copy_databases.log
```

Then copy the catalog of the library of the test set to a local folder, and give that folder as `--dir`. The run then reads and writes nothing on the music share:

```bash
mkdir -p data/lossless
cp /Volumes/TheLibrary/Audio/Lossless/catalog.db data/lossless/catalog.db
```

Then run the full test command:

```bash
python src/plex_tagger.py \
  --dir data/lossless \
  --library lossless \
  --plex-library-db data/plex_db/com.plexapp.plugins.library.db \
  --plex-blobs-db data/plex_db/com.plexapp.plugins.library.blobs.db \
  --data-dir data/run_plex_db \
  --catalog-dir data/run_catalogs \
  --test-server-dir /Volumes/docker/plex-test \
  --test-set config/my-test-set.yml \
  --keep-test-library \
  --output-dir results/test_set \
  --log-file logs/test_set.log
```

The terminal shows a numbered progress bar for each step. The log has the details of every step.

What the run does:

1. Copies the databases and the catalog, as a normal run does, and loads the copies into the test server.
2. Makes one test library from the folders of the set on the test server. The music folders are mounted read-only, so no music file can change. The real library is not touched.
3. Runs the steps on the test library: scan, match, merge, the SQL step, fill, and check.
4. Writes the report to `results/test_set/plex_tagger_changes.csv` and the log to `logs/test_set.log`. It writes no finished databases, except with `--keep-test-library`: then it writes them to `--output-dir` and checks them, and they hold the test library. Use a local `--output-dir` for such a run, and never copy those databases into production.
5. Deletes the test library at the end. With `--keep-test-library` it leaves the library, and stops the test server. Each later run loads fresh copies of the databases, so a library left behind is discarded at the next run.

To look at the result:

1. Read the report. A successful run ends with `Run completed successfully` in the log, and no `check` row has the status `failed`.
2. Start the test server with `docker --context synology start plex-test`.
3. Open the Plex web app. It opens on the production server after a sign-in, so choose More in the sidebar and switch to `plex-test`. Check that the identifier in the address bar equals the `machineIdentifier` of `http://<NAS>:32402/identity`. Reload the page after each change.
4. Open the test library and look at the albums the set was chosen for: the album years, the genres of an album and of its artist, the track artists, and that each album folder has its own album.
5. Stop the test server with `docker --context synology stop -t 60 plex-test`.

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
|   |-- library_compare.py
|   |-- scratch_server.py
|   |-- rebuild_library.py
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
    - `plex_data.py` - the copy of the newest databases, read-only access to the copies, the library section ids, and the paths that link a Plex track to its catalog row.
    - `plex_api.py` - the Plex API client, the identity check of the server, and the removal of the token from the log.
    - `plex_changes.py` - the record of a change, the context of a run, and the report.
    - `plex_sql.py` - SQL on copies of the databases of the stopped test server: the search for album rows that hold more than one album folder, the move of tracks and the creation of album rows, the delete of the play state of the music and of every row that points at an item that does not exist (the library and the blobs database), the counts of these rows for the dry run, and the checks of the edited files.
    - `library_compare.py` - what Plex must hold for each track, album, and artist (from the catalog), the state that Plex holds (from a database copy or from the API), the differences, and the calls that fill the library.
    - `scratch_server.py` - the control of the test server: the Docker commands, the address, the stop, the load of the databases, the start and the wait, and the finished databases.
    - `rebuild_library.py` - the steps of the run, in order: the library to work on, the planned changes of the dry run, the empty and the scan, the match and the merge, the SQL step, the fill, the checks, and the check of the finished databases.
    - `01_copy_databases.py` to `04_run_query.py` - the study scripts, numbered in the order they run. They read the Plex databases to study them. The utility does not use them.
- `src/sql/` - the numbered SQL queries behind the findings.
- `tests/` and `pytest.ini` - the tests of the utility (see Testing).
- The folder of the library (`--dir`) - the report of the utility, `plex_tagger_changes.csv`, the log, `plex_tagger.log`, and the finished databases, with no subfolder. The working copies of the databases are in `data/plex_db/` and `data/catalogs/`.
