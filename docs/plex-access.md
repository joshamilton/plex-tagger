# Ways to change the Plex database

This document says how the utility can change the metadata of the music libraries, and what each way can and cannot do. There are two ways: SQL on the database file, and the Plex HTTP API.
## 1. Why SQL is limited

1. Plex builds its own SQLite with two features that standard SQLite lacks: a full-text tokenizer named `collating`, and the `spellfix1` module. Plex also uses the collation `icu_root`. The Plex program holds the tokenizer in its own code.

2. An SQLiteStudio discussion (https://github.com/pawelsalawa/sqlitestudio/discussions/4382) reports that an `UPDATE` of `metadata_items` fails with `unknown tokenizer: collating`. The maintainer says there is no workaround: a tokenizer is registered in C at run time, and its memory address changes at each run.

3. The reason is in the schema. The database holds eight triggers, and all of them copy changes into the full-text tables:

    | Trigger table | Fires on | Writes to |
    |---|---|---|
    | `metadata_items` | `INSERT`, `DELETE`, and `UPDATE` of `title`, `title_sort`, or `original_title` | `fts4_metadata_titles_icu` |
    | `tags` | `DELETE`, and `UPDATE` of `tag` or `tag_type` | `fts4_tag_titles_icu` |
    | `tags` | `INSERT`, and the second step of an `UPDATE` of `tag` or `tag_type`, in both cases only when the new `tag_type` is 0, 1, 2, 4, 6, 207, or 400 | `fts4_tag_titles_icu` |

    There are no other triggers. A standard SQLite cannot write to a full-text table that uses the tokenizer, so the whole statement fails and nothing changes.

4. A trigger runs only on a future change. Dropping the triggers, editing, and recreating them does not bring the search index up to date. The standard FTS4 rebuild command needs the tokenizer, so only Plex's own SQLite can run it.

## 2. SQL on the database file

1. Edits to columns that no trigger lists need no trigger changes. These are `year`, `originally_available_at`, `user_fields`, `parent_id`, `user_thumb_url`, `index`, `absolute_index`, and every column of `metadata_item_settings`, `metadata_item_views`, `play_queues`, `play_queue_items`, `play_queue_generators`, and `taggings`.

2. These edits fire a trigger and fail with a standard SQLite: a change to `title`, `title_sort`, or `original_title`, any insert or delete of a `metadata_items` row, and a change to a row of `tags`.

3. They can run only if the triggers are dropped first. The search index then holds the old titles. A search finds the item under its old title, and not under its new one. A deleted row leaves its search entry behind, and a new row can reuse the row id.

4. Plex must be stopped while the file changes. The local copies hold only the `.db` file. Changes that Plex has not yet merged from its `-wal` file are missing, unless Plex was stopped cleanly before the copy was made. Before the edited file goes back, the old `-wal` and `-shm` files next to it must be removed, so Plex does not apply them to the new file.

5. The utility writes to the database. How the changed file reaches the server (stop Plex, replace the file, remove the old `-wal` and `-shm` files, start Plex) needs its own plan before it is built.

## 3. The Plex HTTP API

Source: the reference at https://developer.plex.tv/pms/. Every call needs an admin token in the header `X-Plex-Token`. Plex does the write with its own SQLite, so the search index stays correct and Plex does not need to stop.

1. Edit an item: `PUT /library/metadata/{ids}` sets fields, such as `title` and a sort title, from query arguments. The reference does not list the field names. Its example uses `title=A New Title&sortTitle=New Title`.

2. Edit many items: `PUT /library/sections/{id}/all?type=<8, 9, or 10>&id=<ids>` sets `field.value` and `field.locked` (0 or 1) for the items that match. It sets genres with `<tagtype>[n].tag.tag`. It can be called without `id` to act on all items of that type.

3. Merge by title: in the call above, setting `title.value` on an album or artist merges it into an existing item with that title, or renames it if none exists. Setting `artist.title.value` and `album.title.value` moves tracks to another album or artist. Tracks are never merged, only renamed.

4. Merge by id: `PUT /library/metadata/{ids}/merge?ids=5,6`. The reference does not say which item survives. Split: `PUT /library/metadata/{ids}/split`.

5. Delete an item: `DELETE /library/metadata/{ids}` deletes the item "and its media". Not tested: whether that deletes files on disk. `PUT /library/sections/{id}/emptyTrash` permanently removes the metadata of missing media.

6. Artwork: the edit call accepts an empty value for `thumb` and `art`, and there is a call that deletes the artwork of an item.

7. Playback history: `GET /status/sessions/history` lists entries and `DELETE /status/sessions/history/{historyId}` deletes one. No call clears all entries. No call is documented for `metadata_item_settings` or the play queues.

8. The API changes one item or one filtered set per call. A server that is starting answers with status 503 and a `Retry-After` header.

## 4. What the API cannot do and SQL can

1. Clear the play state in `metadata_item_settings`, `metadata_item_views`, and the play queue tables (no API call found).

2. Change a column for all tracks of a library in one statement, such as emptying `year` and `originally_available_at` (the API may do this with `field.value` empty; not tested).
