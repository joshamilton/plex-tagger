# plex-tagger

Copyright (c) 2026, Joshua J. Hamilton  
Email: <joshamilton@gmail.com>  
URL: <https://www.linkedin.com/in/joshamilton/>  
URL: <https://github.com/joshamilton/plex-tagger>  
All rights reserved.

## Overview

A command-line utility for managing my Plex music library, plus related scripts used to understand the Plex database structure. This tool helps ensure that Plex's database reflects the audio file tags. The tool was written to reflect my personal idiosyncrasies, so it is probably not suitable for general use.

**Note**: The utility is not yet written. The rules that the utility will enforce are in `docs/rules.md`.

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

Not yet written.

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

Copies the `.db` file of each database. Replaces the existing copy with the latest version from the NAS.

- `--source-dir` - Folder with the Plex databases (default: the NAS path above).
- `--dest-dir` - Folder for the copies (default: `data/plex_db`).
- `--use-backup` - Copy the nightly backup of this date (`YYYY-MM-DD`) instead of the live file (default: copy the live file).
- `--overwrite` - Replace copies that already exist, even if the NAS file is not newer (default: replace a copy only if the NAS file is newer).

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

## Repo structure

```text
plex-tagger/
|-- README.md
|-- .gitignore
|-- config/
|   `-- plex-tagger.yml
|-- docs/
|   |-- plex-schema.md
|   |-- rules.md
|-- src/
|   |-- plex_tagger_helper.py
|   |-- 01_copy_databases.py
|   |-- 02_export_structure.py
|   |-- 03_export_tables.py
|   |-- 04_run_query.py
|   `-- sql/
|-- data/       (local copies of the databases; ignored by git)
|-- results/    (outputs; ignored by git)
`-- logs/       (ignored by git)
```

- `config/` - the conda environment.
- `docs/` - how the Plex databases are built (`plex-schema.md`) and the ways to change them (`plex-access.md`)
- `src/` - the study scripts, numbered in the order they run, and `plex_tagger_helper.py` with the functions they share. The utility will be added here.
- `src/sql/` - the numbered SQL queries behind the findings.
