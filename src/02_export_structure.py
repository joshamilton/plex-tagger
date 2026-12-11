#!/usr/bin/env python
################################################################################
### 02_export_structure.py
### Copyright (c) 2026, Joshua J. Hamilton
### Email: <joshamilton@gmail.com>
### URL: <https://www.linkedin.com/in/joshamilton/>
### URL: <https://github.com/joshamilton/plex-tagger>
### All rights reserved.
### Export the structure of the local Plex database copies: a table overview,
### the columns of every table, the table relationships, and a file that
### Lucidchart can import as an entity relationship diagram.
################################################################################

################################################################################
### Import packages
################################################################################

# Standard library imports
import argparse
import csv
import logging
import re
import sqlite3
import sys
from pathlib import Path
from typing import Optional

# Third-party imports
from tqdm import tqdm

# Local imports
from plex_tagger_helper import (
    DATABASE_FILES,
    DEFAULT_DATA_DIR,
    LOG_LEVELS,
    find_fts_tables,
    list_tables,
    open_database,
    quote_identifier,
    setup_logging,
)

################################################################################
### Constants
################################################################################

DEFAULT_OUTPUT_DIR = Path("results") / "02_structure"

# The Lucidchart import file has 11 columns and no header line: engine, database,
# table, column, position, type, maximum size, constraint, referenced database,
# referenced table, referenced column. "N" marks an empty value.
LUCIDCHART_ENGINE = "custom"
LUCIDCHART_EMPTY = "N"

logger = logging.getLogger(__name__)

################################################################################
### Command-line arguments
################################################################################

def parse_arguments() -> argparse.Namespace:
    """Parse command-line arguments.

    argparse exits with status 2 when the arguments are invalid.

    Returns:
        Parsed arguments namespace.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Export the structure of the local Plex database copies. For each database "
            "(library, blobs) this writes four CSV files: <db>_overview.csv (tables, rows, "
            "sizes), <db>_columns.csv (columns and types), <db>_relationships.csv (declared "
            "and inferred links between tables), and <db>_lucidchart.csv (for import into "
            "Lucidchart)."
        ),
        epilog="For more information, see README.md",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        metavar="DIR",
        help=f"Folder with the local database copies (default: {DEFAULT_DATA_DIR})",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        metavar="DIR",
        help=f"Output folder (default: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--include-fts",
        action="store_true",
        help="Put the full-text search tables in the Lucidchart and relationships files "
        "(default: leave them out; they are always in the overview and columns files)",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        choices=LOG_LEVELS,
        default="INFO",
        metavar="LEVEL",
        help="Logging level: DEBUG, INFO, WARNING, ERROR, CRITICAL (default: INFO)",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=Path("logs") / f"{Path(__file__).stem}.log",
        metavar="FILE",
        help="Path to log file (default: logs/02_export_structure.log)",
    )
    return parser.parse_args()

################################################################################
### Reading functions
################################################################################

def read_columns(connection: sqlite3.Connection, table: str) -> list[dict]:
    """Read the columns of one table.

    Args:
        connection: An open connection
        table: The table name

    Returns:
        One dict per column: position, name, type, not_null, default, pk_position.
        An empty list if SQLite cannot read the table definition (for example a
        full-text table that needs a tokenizer this SQLite does not have).
    """
    try:
        rows = connection.execute(f"PRAGMA table_info({quote_identifier(table)})").fetchall()
    except sqlite3.Error as e:
        logger.warning(f"Cannot read the columns of {table}: {e}")
        return []
    return [
        {"position": cid + 1, "name": name, "type": col_type or "", "not_null": notnull,
         "default": default if default is not None else "", "pk_position": pk}
        for cid, name, col_type, notnull, default, pk in rows
    ]


def read_row_count(connection: sqlite3.Connection, table: str) -> Optional[int]:
    """Count the rows of one table.

    Args:
        connection: An open connection
        table: The table name

    Returns:
        The row count, or None if the table cannot be read
    """
    try:
        return connection.execute(f"SELECT COUNT(*) FROM {quote_identifier(table)}").fetchone()[0]
    except sqlite3.Error as e:
        logger.warning(f"Cannot count the rows of {table}: {e}")
        return None


def read_sizes(connection: sqlite3.Connection) -> Optional[dict[str, int]]:
    """Read the bytes used by every table and index, from the dbstat table.

    Args:
        connection: An open connection

    Returns:
        A dict from object name (table or index) to bytes, or None if this
        SQLite build has no dbstat table
    """
    try:
        rows = connection.execute("SELECT name, SUM(pgsize) FROM dbstat GROUP BY name").fetchall()
    except sqlite3.Error as e:
        logger.warning(f"No size information (dbstat is not available): {e}")
        return None
    return {name: size for name, size in rows}


def read_declared_keys(connection: sqlite3.Connection, table: str) -> list[dict]:
    """Read the foreign keys declared in a table definition.

    Args:
        connection: An open connection
        table: The table name

    Returns:
        One dict per declared key: from_column, to_table, to_column
    """
    try:
        rows = connection.execute(f"PRAGMA foreign_key_list({quote_identifier(table)})").fetchall()
    except sqlite3.Error:
        return []
    return [{"from_column": r[3], "to_table": r[2], "to_column": r[4] or "id"} for r in rows]


def infer_target_table(column: str, table: str, table_names: set[str]) -> Optional[str]:
    """Guess which table a column ending in _id points to.

    Plex declares almost no foreign keys, but it names link columns after the
    table they point to (library_section_id -> library_sections). parent_id
    points to the same table.

    Args:
        column: The column name
        table: The table that holds the column
        table_names: Names of the tables that may be targets

    Returns:
        The target table name, or None if no table matches
    """
    if not column.endswith("_id") or column == "id":
        return None
    base = column[:-3]
    if base == "parent":
        return table
    candidates = [base, base + "s", base + "es"]
    if base.endswith("y"):
        candidates.append(base[:-1] + "ies")
    for candidate in candidates:
        if candidate in table_names:
            return candidate
    return None

################################################################################
### Building functions
################################################################################

def split_type(declared: str) -> tuple[str, str]:
    """Split a declared type such as varchar(255) into a name and a length.

    Args:
        declared: The declared type

    Returns:
        The type name and the length (empty if there is none)
    """
    match = re.match(r"^\s*([^(]*?)\s*\(\s*(\d+)\s*\)", declared)
    if match:
        return match.group(1), match.group(2)
    return declared.strip(), ""


def describe_database(label: str, connection: sqlite3.Connection, include_fts: bool) -> dict:
    """Read the structure of one database.

    Args:
        label: Short database label (library or blobs)
        connection: An open connection
        include_fts: Keep full-text tables in the relationships and Lucidchart rows

    Returns:
        A dict with the lists overview, columns, relationships, and lucidchart
        (each a list of rows ready to write)
    """
    tables = list_tables(connection)
    virtual, shadow = find_fts_tables(tables)
    sizes = read_sizes(connection)

    # Index names by table, to add their bytes to each table.
    index_rows = connection.execute(
        "SELECT tbl_name, name FROM sqlite_master WHERE type = 'index'"
    ).fetchall()
    indexes_by_table: dict[str, list[str]] = {}
    for table_name, index_name in index_rows:
        indexes_by_table.setdefault(table_name, []).append(index_name)

    overview, columns = [], []
    columns_by_table: dict[str, list[dict]] = {}
    for table in tqdm(tables, desc=f"Reading {label}"):
        name = table["name"]
        kind = "full-text" if name in virtual else "full-text shadow" if name in shadow else "table"
        table_columns = read_columns(connection, name)
        columns_by_table[name] = table_columns
        for column in table_columns:
            columns.append({"database": label, "table": name, **column})

        table_bytes = index_bytes = total_bytes = ""
        if sizes is not None:
            table_bytes = sizes.get(name, 0)
            index_bytes = sum(sizes.get(i, 0) for i in indexes_by_table.get(name, []))
            total_bytes = table_bytes + index_bytes
        overview.append({
            "database": label, "table": name, "kind": kind,
            "columns": len(table_columns) if table_columns else "",
            "rows": "" if (n := read_row_count(connection, name)) is None else n,
            "indexes": len(indexes_by_table.get(name, [])),
            "table_bytes": table_bytes, "index_bytes": index_bytes, "total_bytes": total_bytes,
        })
    overview.sort(key=lambda r: (r["total_bytes"] == "", -(r["total_bytes"] or 0), r["table"]))

    # Relationships: declared keys first, then guesses from column names.
    kept = [t["name"] for t in tables if include_fts or (t["name"] not in virtual and t["name"] not in shadow)]
    kept_set = set(kept)
    with_id = {n for n in kept if any(c["name"] == "id" for c in columns_by_table[n])}
    relationships, seen = [], set()
    for name in kept:
        for key in read_declared_keys(connection, name):
            relationships.append({"database": label, "from_table": name, "from_column": key["from_column"],
                                  "to_table": key["to_table"], "to_column": key["to_column"], "source": "declared"})
            seen.add((name, key["from_column"]))
        for column in columns_by_table[name]:
            if (name, column["name"]) in seen:
                continue
            target = infer_target_table(column["name"], name, with_id)
            if target:
                relationships.append({"database": label, "from_table": name, "from_column": column["name"],
                                      "to_table": target, "to_column": "id", "source": "inferred"})

    # Lucidchart rows. One row per column. A column that is both a primary key
    # and a foreign key is written as a foreign key. The three referenced values
    # are all filled or all "N".
    links = {(r["from_table"], r["from_column"]): r for r in relationships}
    database = f"plex_{label}"
    lucidchart = []
    for name in kept:
        for column in columns_by_table[name]:
            type_name, length = split_type(column["type"])
            link = links.get((name, column["name"]))
            if link:
                key = ["FOREIGN KEY", database, link["to_table"], link["to_column"]]
            elif column["pk_position"]:
                key = ["PRIMARY KEY"] + [LUCIDCHART_EMPTY] * 3
            else:
                key = [LUCIDCHART_EMPTY] * 4
            lucidchart.append([LUCIDCHART_ENGINE, database, name, column["name"],
                               column["position"], type_name or "TEXT",
                               length or LUCIDCHART_EMPTY, *key])
    return {"overview": overview, "columns": columns, "relationships": relationships,
            "lucidchart": lucidchart, "kept": kept_set}

################################################################################
### Writing functions
################################################################################

def write_rows(path: Path, header: Optional[list[str]], rows: list[list]) -> None:
    """Write a CSV file.

    Args:
        path: Output file
        header: Column names, or None to write no header line
        rows: Rows of values
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if header is not None:
            writer.writerow(header)
        writer.writerows(rows)
    logger.info(f"Wrote {len(rows)} rows to {path}")


def write_dicts(path: Path, rows: list[dict], header: list[str]) -> None:
    """Write a list of dicts as a CSV file.

    Args:
        path: Output file
        rows: The rows, as dicts keyed by the header names
        header: Column names, in output order
    """
    write_rows(path, header, [[row[h] for h in header] for row in rows])

################################################################################
### Main function
################################################################################

def main() -> None:
    """Run the script: parse arguments, set up logging, and export the structure."""
    args = parse_arguments()
    setup_logging(args.log_level, args.log_file)

    try:
        paths = {label: args.data_dir / name for label, name in DATABASE_FILES.items()}
        for path in paths.values():
            if not path.exists():
                logger.error(f"Database copy not found: {path} (run 01_copy_databases.py first)")
                sys.exit(3)
        logger.info("Structure export started")
        for label, path in paths.items():
            connection = open_database(path)
            try:
                result = describe_database(label, connection, args.include_fts)
            finally:
                connection.close()
            out = args.output_dir
            write_dicts(out / f"{label}_overview.csv", result["overview"],
                        ["database", "table", "kind", "columns", "rows", "indexes",
                         "table_bytes", "index_bytes", "total_bytes"])
            write_dicts(out / f"{label}_columns.csv", result["columns"],
                        ["database", "table", "position", "name", "type", "not_null", "default", "pk_position"])
            write_dicts(out / f"{label}_relationships.csv", result["relationships"],
                        ["database", "from_table", "from_column", "to_table", "to_column", "source"])
            write_rows(out / f"{label}_lucidchart.csv", None, result["lucidchart"])
        logger.info("Structure export completed successfully")
    except FileNotFoundError as e:
        logger.error(f"File not found: {e}")
        sys.exit(3)
    except PermissionError as e:
        logger.error(f"Permission denied: {e}")
        sys.exit(3)
    except sqlite3.DatabaseError as e:
        logger.error(f"Invalid database: {e}")
        sys.exit(4)
    except (ValueError, TypeError) as e:
        logger.error(f"Invalid data: {e}")
        sys.exit(4)
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
