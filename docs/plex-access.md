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

5. The utility writes the SQL changes to its own copy of the database files, while no server runs, and never to the production files. The owner copies the finished files into production (see section 5).

## 3. The Plex HTTP API

Source: the reference at https://developer.plex.tv/pms/. Every call needs an admin token in the header `X-Plex-Token`. Plex does the write with its own SQLite, so the search index stays correct and Plex does not need to stop.

1. Edit an item: `PUT /library/metadata/{ids}` sets fields, such as `title` and a sort title, from query arguments. The reference does not list the field names. Its example uses `title=A New Title&sortTitle=New Title`.

2. Edit many items: `PUT /library/sections/{id}/all?type=<8, 9, or 10>&id=<ids>` sets `field.value` and `field.locked` (0 or 1) for the items that match. It sets genres with `<tagtype>[n].tag.tag`. It can be called without `id` to act on all items of that type.

3. Merge by title (not tested; the reference says so): in the call above, setting `title.value` on an album or artist merges it into an existing item with that title, or renames it if none exists. The call with `title.value` returns 400 for an album. Setting `artist.title.value` and `album.title.value` moves tracks to another album or artist. Tracks are never merged, only renamed.

4. Merge by id: `PUT /library/metadata/{survivor}/merge?ids=<other ids, comma separated>` (tested on a test server, for artists). The item in the path survives. The items in `ids` are deleted (they answer 404 afterward), and all their albums and tracks move to the survivor, with the same counts. One call merges a group of 3 rows (`ids=6,7`). Albums that have the same title under the merged artists are not merged by Plex: they stay separate albums under the survivor. A search of the library finds the surviving artist once. Not tested: merging items of different types or of different sections. The reference does not say which item survives, so this was found by the test. Split: `PUT /library/metadata/{ids}/split` (not tested).

5. Delete an item: `DELETE /library/metadata/{ids}` deletes the item "and its media". Not tested: whether that deletes files on disk. `PUT /library/sections/{id}/emptyTrash` permanently removes the metadata of missing media.

6. Artwork: the edit call accepts an empty value for `thumb` and `art`, and there is a call that deletes the artwork of an item.

7. Playback history: `GET /status/sessions/history` lists entries and `DELETE /status/sessions/history/{historyId}` deletes one. No call clears all entries. No call is documented for `metadata_item_settings` or the play queues.

8. Tested on a test server (an album in a music library):
    - `PUT /library/sections/{id}/all?type=9&id=<album>&year.value=<year>&year.locked=1` sets the year. It leaves `originally_available_at` as it was.
    - The same call with `titleSort.value=<text>&titleSort.locked=1` sets the sort title.
    - The title of an album: `PUT /library/metadata/{id}?title=<text>` or `?title.value=<text>&title.locked=1` works, and a search finds the new title right after. The `/all` call with `title.value` or `album.title.value` returns 400 for an album.
    - Merging artists: see item 4.
    - Not tested: clearing a field with an empty value, the track artist, and the disc number.

9. The API changes one item or one filtered set per call. A server that is starting answers with status 503 and a `Retry-After` header.

10. Reading one item: `GET /library/metadata/{id}` answers with the item (`type`, `title`, and the section id `librarySectionID` in the container). A deleted or merged item answers 404 (tested). Listing the artists of a section: `GET /library/sections/{id}/all?type=8`, with `X-Plex-Container-Size=0` for the total only (tested). The global search `GET /hubs/search` lists same-name artists of all libraries, so a check of one library uses the section call.

## 4. What the API cannot do and SQL can

1. Clear the play state in `metadata_item_settings`, `metadata_item_views`, and the play queue tables (no API call found).

2. Change a column for all tracks of a library in one statement, such as emptying `year` and `originally_available_at` (the API may do this with `field.value` empty; not tested).

## 5. How the utility uses both methods in one run

The utility never sends a call to the production server and never writes to the production files. One run does this:

1. The owner stops the production Plex server. The utility copies the databases.
2. API step: the copies are put into a scratch server (the test server). The utility does this itself (tested): it stops the server cleanly (`docker stop -t 60`, which leaves only the two `.db` files, no `-wal` and no `-shm`), copies the two database files into its `Databases` folder, and starts it. Docker reports the published port only while the container runs, so the address is read after the start. The token and the machine identifier of the server are read from its `Preferences.xml`. The utility sends the API calls of section 3 to the scratch server, which makes the changes with its own SQLite. Then the scratch server is stopped cleanly, so its databases are complete (tested: the `.db` file holds all the changes), and the utility copies the two files out as the finished databases and checks them (tested: the checks pass, and the web app of the scratch server shows the changes after a start).
3. SQL step: with no server running, the utility writes the changes of section 2 into the finished database files (tested with a standard SQLite on the columns and tables that no trigger lists).
4. The owner copies the finished files into production, and starts Plex. Any play history that production records between the copy and the copy-back is lost, so Plex stays stopped for the whole run.

Steps for the owner to put the finished files into production (tested: the owner did them, and Plex started and showed the result; `<production-databases>` is the `Databases` folder of the production server, `<nas-address>` the address of the NAS):

1. Stop Plex in Package Center. Check that it is stopped: `curl -s -m 5 http://<nas-address>:32400/identity` gives no answer.
2. Run the utility with the defaults, so that it copies the databases of the stopped server. Check that the log ends with `Run completed successfully` and that every row of the report is `applied`. A run made while Plex was running misses the `-wal` content and loses later plays, so do not copy the finished files of such a run into production.
3. On the NAS, save the files: `ls -la <production-databases>` (keep the listing of owners and modes), then `cp -a <production-databases>/. <backup-folder>/`.
4. Copy the two finished files over the production files with `cp`, without deleting the old files first.
5. Check that the sizes equal the sizes of the finished files, and that the owners and modes equal the listing of step 3.
6. Remove the old `-wal` and `-shm` files of both databases (`rm -f`).
7. Start Plex in Package Center. The first start can take several minutes.
8. Check in the web app of production: the identifier in the address bar is the one of production, the counts and the examples of the rule are right, a track plays, and Home, the other libraries, and the users work.
9. To undo: stop Plex, copy the saved files over the production files, remove the `-wal` and `-shm` files, and start Plex.

Tested in production: the finished files copied over the production files, with the old `-wal` and `-shm` files removed, and Plex started on them, as in the steps above (the first rule). Tested also (a test server, and a second server with another identity and no claim): the scratch server starts on a fresh copy of the databases swapped into its folder, and its API changes and the SQL changes are in the finished files after a clean stop. A server with another machine identifier opens the finished files without errors, with the same row counts. Claimed to an account and opened in the web app (on an unedited copy of the production databases), such a server showed the libraries, the artists and albums, the Home screen, the users, and played a track as the production server does. The machine identifier is not stored in the databases. While a server starts, `/identity` answers 503 until its startup maintenance is done.

Not tested:

- Whether the owner and the mode of the production files stay as before after the copy. The files there have mode 777 with ACLs, and Plex runs as the package user. Plex started and ran on the copied files, so copy over the existing files, and remove the old `-wal` and `-shm` files before Plex starts.
