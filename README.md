# plex-tagger

Copyright (c) 2026, Joshua J. Hamilton  
Email: <joshamilton@gmail.com>  
URL: <https://www.linkedin.com/in/joshamilton/>  
URL: <https://github.com/joshamilton/plex-tagger>  
All rights reserved.

## Overview

A command-line utility for managing my Plex music library, plus related scripts used to understand the Plex database structure. This tool helps ensure that Plex's database reflects the audio file tags. The tool was written to reflect my personal idiosyncrasies, so it is probably not suitable for general use.

The utility is `src/plex_tagger.py`. It copies the latest databases at the start of each run, and never touches the production Plex server:. All work happens on the copies and on a scratch server, and I copy the result into production by hand (see Usage). The rules that the utility enforces are described in Rules.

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

`src/plex_tagger.py` is one command with no subcommands. It does not touch the production Plex server. It works on copies of the databases and on a scratch Plex server (the test server `plex-test`), and I move the result into production by hand.

### Production workflow:

1. I stop Plex on the NAS.
2. I run `plex_tagger.py`, which performs these steps:
    1. Copies the latest databases to local working folders. The source of each is a command-line option:
        - the Plex library database (`--plex-library-db`)
        - the Plex blobs database (`--plex-blobs-db`)
        - the `Lossless` music-tagger catalog (`--lossless-catalog`)
        - the `Lossy` music-tagger catalog (`--lossy-catalog`)
    2. Compares the working copies against the rules in the registry (`src/rules/__init__.py`), to identify all items requiring changes.
    3. Stops the scratch server, puts the copies of the databases into it, and restarts the scratch server.
    4. Applies the rules that use the Plex API to the scratch server, and stops at the first change that fails. Then stops the scratch server.
    5. Applies the rules that use SQL to the database files.
    6. Writes the report, and copies the finished databases from the scratch server to `finished/` in the output folder.
3. I read the report, and check the result in the web interface of the scratch server. After a sign-in, the web interface opens on the production server. Don't forget to switch to the `plex-test` server! The utility leaves the scratch server stopped. I start it with `docker --context synology start plex-test`, and stop it again with `docker --context synology stop -t 60 plex-test` when I am done.
4. I copy the finished databases into production, and restart Plex.

With `--dry-run`, the utility copies the databases, finds the changes, and writes the report. It starts no server and changes no database.

Options:

- `--plex-library-db FILE` - Plex library database to copy
- `--plex-blobs-db FILE` - Plex blobs database to copy 
- `--lossless-catalog FILE` - Lossless catalog database to copy
- `--lossy-catalog FILE` - Lossy catalog database to copy
- `--data-dir DIR` - Location for working copies of the Plex databases (default: `data/plex_db`).
- `--catalog-dir DIR` - Location for working copies of the catalog databases (default: `data/catalogs`).
- `--library {lossless,lossy,both}` - Libraries the rules work on (default: `both`).
- `--test-server-dir DIR` - Folder of the scratch server (the test server) on the NAS. Not used with `--dry-run`.
- `--dry-run` - Copy the databases, write the report, and change nothing.
- `--output-dir DIR` - Folder for the report, and for the finished databases in its subfolder `finished` (default: `results/plex_tagger`).
- `--log-level LEVEL` - `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL` (default: `INFO`).
- `--log-file FILE` - Log file, replaced on each run (default: `logs/plex_tagger.log`).

A rule may add options of its own. Run `python src/plex_tagger.py --help` to see them.

Report: `plex_tagger_changes.csv` in `--output-dir`, with one row for each change of every rule. The header row is written even when there are no changes. The columns are:

- `rule`, `library` (`lossless` or `lossy`), `item_type` (`artist`, `album`, `track`, or `play_state`), and `item_id` (the Plex row id, as text; empty for a batch).
- `count` - the number of items the change covers.
- `where`, `field`, `old_value`, and `new_value` - what is changed, and from what to what.
- `method` - `api` or `sql`.
- `status` - `planned` (a dry run, or a change that was not reached), `applied`, `skipped`, or `failed`. The `message` column holds the reason for `skipped` or `failed`, or a note from the rule.

Exit codes:

- 0 - success.
- 1 - unexpected error
- 2 - invalid command-line arguments
- 3 - a file is missing or cannot be read or written
- 4 - invalid data

Production commands. Every option is shown with its default, so that each can be changed. First run with `--dry-run` and read the report (`results/plex_tagger/plex_tagger_changes.csv`). It copies the databases, which takes a few minutes, and changes nothing:

#### Dry-run

```bash
python src/plex_tagger.py \
  --plex-library-db "/Volumes/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db" \
  --plex-blobs-db "/Volumes/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db" \
  --lossless-catalog /Volumes/TheLibrary/Audio/Lossless/catalog.db \
  --lossy-catalog /Volumes/TheLibrary/Audio/Lossy/catalog.db \
  --data-dir data/plex_db \
  --catalog-dir data/catalogs \
  --library both \
  --test-server-dir /Volumes/docker/plex-test \
  --output-dir results/plex_tagger \
  --log-level INFO \
  --log-file logs/plex_tagger.log \
  --dry-run
```

When the report is right, stop Plex in production (see the workflow above) and run the `live` command below. The databases are copied from the production files, and the finished databases are written to `results/plex_tagger/finished/`:`

#### Live Run

```bash
python src/plex_tagger.py \
  --plex-library-db "/Volumes/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db" \
  --plex-blobs-db "/Volumes/PlexMediaServer/AppData/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db" \
  --lossless-catalog /Volumes/TheLibrary/Audio/Lossless/catalog.db \
  --lossy-catalog /Volumes/TheLibrary/Audio/Lossy/catalog.db \
  --data-dir data/plex_db \
  --catalog-dir data/catalogs \
  --library both \
  --test-server-dir /Volumes/docker/plex-test \
  --output-dir results/plex_tagger \
  --log-level INFO \
  --log-file logs/plex_tagger.log
```

Every option has a default, so `python src/plex_tagger.py --dry-run` and `python src/plex_tagger.py` run the same commands.

## Rules

The utility goes through the rules in `src/rules/__init__.py`, in order. Each rule that is implemented is described here: what the rule enforces, what the utility changes, the method (API or SQL), and the options the rule adds.

### duplicate-artists

Enforces: each artist has one row per library.

What the utility changes: for each group it merges the other rows into the row with the lowest id (the oldest). Moves the albums and tracks of the merged rows to the surviving row, and deletes the merged rows.

Method: API, on the scratch server.

Report: one row for each group. `item_id` is the surviving row, `count` is the number of rows in the group, `where` is the artist name, `old_value` lists the rows as `<id> (<albums> albums, <tracks> tracks)`, `new_value` is the surviving id, and `message` notes any album titles that occur under more than one row.

Options: none.

## Testing

The tests use temporary SQLite files and a local HTTP stub. They never use the NAS or a Plex server.

```bash
mamba activate plex-tagger
pytest
```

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
|-- config/
|   |-- plex-tagger.yml
|   |-- plex-test-compose-template.yaml
|   `-- plex-test-compose.yaml    (your copy of the template; do not commit)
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
|   |-- scratch_server.py
|   |-- rules/
|   |   |-- __init__.py
|   |   `-- duplicate_artists.py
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

- `config/` - the conda environment (`plex-tagger.yml`) and the compose template of the test server (`plex-test-compose-template.yaml`) and your filled-in copy of it (`plex-test-compose.yaml`, not committed; see Test server).
- `docs/` - how the Plex databases are built (`plex-schema.md`) and the ways to change them (`plex-access.md`)
- `src/` - the utility and the study scripts.
    - `plex_tagger.py` - the utility: the command line, the run, and the loop over the rules.
    - `plex_tagger_helper.py` - functions shared by the utility and the study scripts: logging, opening and copying a database, and CSV values.
    - `plex_data.py` - the copy of the newest databases, read-only access to the copies, the library section ids, and the paths that link a Plex track to its catalog row.
    - `plex_api.py` - the Plex API client, the identity check of the server, and the removal of the token from the log.
    - `plex_changes.py` - the record of a change, the context of a run, and the report.
    - `scratch_server.py` - the control of the scratch server: the Docker commands, the address, the stop, the load of the databases, the start and the wait, and the finished databases.
    - `rules/` - one module for each rule (`duplicate_artists.py`), and the registry (`__init__.py`) that lists the rules in the order they run.
    - `01_copy_databases.py` to `04_run_query.py` - the study scripts, numbered in the order they run. They read the Plex databases to study them. The utility does not use them.
- `src/sql/` - the numbered SQL queries behind the findings.
- `tests/` and `pytest.ini` - the tests of the utility (see Testing).
- `results/plex_tagger/` - the report of the utility, `plex_tagger_changes.csv`, and the finished databases in `finished/`. The log is `logs/plex_tagger.log`, and the working copies of the databases are `data/plex_db/` and `data/catalogs/`.
