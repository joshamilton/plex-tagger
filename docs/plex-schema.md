# Plex database findings

This document describes how the Plex databases hold the metadata of music libraries: which tables and columns exist, what they contain, and how they link. It also describes where Plex keeps the picture files of an item. The findings come from a copy of the live databases, and for files and API answers from the server. Statements about the database were shown by a query on a copy.

## 1. The two databases

1. The library database (`com.plexapp.plugins.library.db`) holds almost all tables. The tables that hold most of the data are `media_parts`, `metadata_items`, `media_streams`, and `media_items`.

2. The blobs database (`com.plexapp.plugins.library.blobs.db`) has the same table definitions, but only its `blobs` table has rows. Its rows are gzip data linked to a `media_stream` row (`linked_type`). It holds no images, so posters and backgrounds are not in it.

3. Plex stores times as whole seconds since 1970-01-01 00:00:00 UTC (for example `added_at`, `created_at`, `originally_available_at`).

4. Plex declares almost no foreign keys. The links between tables follow column names such as `metadata_item_id` and `library_section_id`.

5. Standard SQLite cannot read some Plex tables: the full-text tables (tokenizer `collating`) and the `spellfix` tables. Indexes use a collation `icu_root` that standard SQLite lacks.

6. The library database has eight triggers. They copy changes of `metadata_items` (insert, delete, and update of `title`, `title_sort`, or `original_title`) and of `tags` (insert, delete, and update of `tag` or `tag_type`) into the full-text tables. A write that fires one fails in a standard SQLite. No other table has a trigger.

## 2. Libraries and the item hierarchy

- A server has libraries of at least three types: movie, TV, and music. `library_sections` lists the existing libraries. A deleted library is not in the table, but other tables can keep rows with its id.

- Music items are all in `metadata_items`. The column `metadata_type` says what an item is: 8 for an artist, 9 for an album, 10 for a track.

- A movie is one `metadata_items` row with `metadata_type` 1. Its file is found the same way as the file of a track (below).

- `parent_id` links a track to its album row and an album to its artist row.

- The file of a track: `metadata_items.id` leads to `media_items.metadata_item_id`, then `media_parts.media_item_id`, and `media_parts.file` holds the path. `media_parts.directory_id` leads to `directories.path`. The folders of a library are in `section_locations.root_path`.

- Accounts are in `accounts`.

## 3. Where each field of the Edit dialog is stored

Plex shows an Edit dialog for each artist, album, and track. Each field has a lock icon. All fields below are columns of `metadata_items`, except where another table is named.

| Item | Edit dialog field | Column or table | Notes |
|---|---|---|---|
| Artist | Artist | `title` | |
| Artist | Sort Artist | `title_sort` | See section 4.5. |
| Artist | Biography | `summary` | |
| Artist, album | Genres | `taggings` joined to `tags` where `tag_type` = 1 | One row per genre, in the order of `taggings.index`. See section 4.6. |
| Album | Album | `title` | |
| Album | Sort Album | `title_sort` | See section 4.5. |
| Album | Originally Available | `originally_available_at` | Seconds since 1970. See section 4.1. |
| Album | Year | `year` | |
| Album | Record Label | `studio` | |
| Album | Review | `summary` | |
| Album | Rating | `rating` | |
| Track | Title | `title` | |
| Track | Track | `index` | |
| Track | Disc | `absolute_index` | |
| Track | Artist | `original_title` | Holds the track artist. See section 4.7. |
| Track | Genres | none | No genre is stored for tracks (`tags_genre` is empty and no taggings exist for tracks). |
| All | Locks | `user_fields` | See section 4.4. |
| All | Poster | `user_thumb_url` | See section 4.8. |
| All | Background | `user_art_url` | |
| Album, artist | Collections, Country | `tags_collection`, `tags_country` | |

The user rating of an item is in `metadata_item_settings.rating`.

The tag types in `tags.tag_type` are: 1 genre, 2 collection, 8 country, 11 label, 300 mood, 301 style, 302 format, 303 subformat, and 305 similar. The API accepts every type on artists, albums, and tracks (tested), and stores each as a `taggings` row, so the Edit dialog does not limit what a row can hold. `studio`, `rating`, `tagline`, `summary`, and `content_rating` are columns of `metadata_items` on every type. The API clears each of them with an empty value, removes a tag by name (`<tag>[].tag.tag-`), and removes the user rating of the account of the token (`/:/rate` with rating -1) (tested). A track does not store the album artist or the album. Plex shows them from the rows above it.

## 4. Details by topic

### 4.1 Album dates

- An album date is stored in `originally_available_at`. The usual value is midnight UTC on January 1 of the year.

- The exception is for albums with year `1970`, which Plex stores as 0.

- A date before 1970 is a negative number: January 1 of the year, 00:00 UTC, as seconds before 1970 (`calendar.timegm`). In Plex's own backup of 2026-12-18, all 1,595 music albums with a year before 1970 held exactly that value, and 16,997 of the 17,126 albums with a year and a date held January 1 of their year.

### 4.2 Duplicate rows

- A duplicate artist group is two or more rows with the same library and `title`.

- A duplicate album group is two or more rows with the same library, the same artist row (`parent_id`), and the same `title`.

- The tracks of one album can be split between the rows of a duplicate group, so that each row holds some of the tracks.

- The tracks of a duplicate album group can be in the same folder or in more than one folder.

- The `guid` of an album row contains its own row id, so it does not identify duplicates.

- The column `hash` of an item is the SHA-1 of its `guid` text, as 40 lowercase hex digits. This held for all 265,652 rows of `metadata_items` with a `guid` and a `hash` in Plex's own backup of 2026-12-18 (260,795 of them in the two music sections), which no tool of this repo had changed. A row whose `guid` changes needs a new `hash`, or the pictures of its bundle folder (section 4.8) are looked up under the wrong name.

- The `guid` of a track row has the form `com.plexapp.agents.none://<album row id>/<disc>/<track number>?lang=<language>`, so it contains the row id of its album. A library that is made again gets new row ids and therefore new guids for all tracks.

- A new item first gets a temporary `guid` of the form `local://<row id>`. The update of the music agent replaces it with the final `guid` of its kind (above). A track that the scanner adds after the agent has updated its album keeps the temporary `guid` (traced in the log for an album of several disc folders: the album was updated 6 to 18 seconds before the scanner added the later disc folders). A refresh of the album (`PUT /library/metadata/{id}/refresh?force=1`) gives these tracks their final `guid` (tested). The final `guid` of every other item of a library followed these formulas exactly (tested on a copy of a library): the `guid` of a track holds the row id of its album, `absolute_index` (`-1` when empty), and `index`, and the `guid` of an album or an artist holds its own row id.
- The scan puts a track into the first album row of the same artist and title in which the position of the track is free. The position is the disc number (`-1` for a track without a disc number) and the track number, which are also in the `guid` of the track. A track whose position is taken in every row starts a new row (tested on a test server, with 60 groups of folders that share an artist and an `ALBUM` tag). The year of the folder plays no part.

- The scan reads the position of a track from the columns `absolute_index` (disc) and `index` (track number) of the tracks that are in the row, not from the `guid`. After a disc or track number of a track was changed through the API, the `guid` still holds the old values, and a track of a second folder with the same artist and `ALBUM` tag was placed by the new values (tested: a second copy of an album went into the row of the first copy exactly where the changed positions were free, 5 of 17 tracks). Merging the two rows afterward kept all tracks and the locked values.

- So two folders of one artist with the same `ALBUM` tag and different years are separate rows only if each later folder has only positions that the rows already hold. A folder with tracks that have a disc number and a folder with tracks that have none never collide, and are one row. Whether a scan order can separate a group depends on the positions of its folders (a folder that is scanned first must hold every position of the folders after it). A row that holds two folders has the lower id when the folder with fewer positions was scanned first.

- The order in which a scan reaches the folders of a group is not known in advance. It was not the order of the paths, the order of the folders of the library, or the order of the track counts (each predicted wrongly the rows that a scan mixed, tested on six test libraries of real files). The order "the folder with the fewest positions first" gave every row that a scan mixed, and more rows, so it names the most that a scan can mix.

- A scan sets the track artist (`original_title`) of a FLAC track only when its `ARTIST` differs from its `ALBUMARTIST` (tested on one scan of a library: all of 3,260 such tracks, none of the 235 with equal tags and none of the tracks without `ALBUMARTIST`). For an MP3 track the scan sets it on every track except one whose `ALBUMARTIST` equals its `ARTIST`.

### 4.3 Track dates

- A track has its own `year` and `originally_available_at`. They are not copied from the album.

- A track can hold the date it was added: its `year` equals the year of `added_at`, and its `originally_available_at` is on the day of `added_at` (the same second, moved by a whole number of hours).

- A track can have no year and no date, or a year and no date, or a date and no year.

- The album `added_at`, `created_at`, and `updated_at` are separate from the album `year`.

### 4.4 Locks

`user_fields` holds the locked fields of an item. It is empty when no field is locked. A locked item has text such as `lockedFields=13|14`, with the lock numbers separated by `|`. An item whose fields were all unlocked through the API can hold `lockedFields=` with an empty list, which also means no lock (Plex's backup of 2026-12-18 had 17,893 such music rows: every Lossy track, 250 Lossy albums, 10 Lossy artists, and 2 Lossless albums, nearly all last updated by the API calls of the old utility on 2026-12-17). The repair writes an empty text in its place.

- Lock 9 is the poster (`thumb`) and lock 10 is the background (`art`) (tested on movie items: locking the two fields through the API added these numbers).

- On one movie item, the API listed ten locked names in an order that matched the ten numbers in ascending order: `title` 1, `titleSort` 2, `studio` 4, `summary` 7, `contentRating` 8, `thumb` 9, `originallyAvailableAt` 13, `year` 14, `genre` 15, and `collection` 16. Apart from 9 and 10, and the numbers in `docs/plex-access.md`, it is not tested that the order gives the right pairs.

### 4.5 Sort titles

`title_sort` is filled for all music items. Plex removes a leading article or an opening quote, and replaces accented letters with plain letters, so the sort title can differ from `title`.

### 4.6 Genres

- A genre is a row in `tags` (`tag_type` 1) joined to the item by `taggings`. The items with genres are artists and albums only. Tracks have none.

- `metadata_items.tags_genre` is a text copy of the genres, separated by `|`. For an artist it can list fewer genres than the taggings.

- `tags_genre` can be empty for an item that has genre taggings.

- A track can hold genres the same way, through `taggings` and `tags_genre`. After the repair of the Lossless library gave every track its `GENRE` tag this way, the API served the genres of every track of a sample of about 400 tracks as the database held them (`GET /library/metadata/{ids}`, tested).

### 4.7 Track artist

The track artist is `original_title` of the track row. It can be empty or equal to the album artist.

### 4.8 Artwork

- `user_thumb_url` holds the poster of an item as a URL such as `metadata://posters/com.plexapp.agents.localmedia_...`. `user_art_url` holds the background.

- Every artist, album, and track row has six picture columns: `user_thumb_url` (poster), `user_art_url` (background), `user_banner_url` (banner), `user_music_url` (theme), `user_clear_logo_url` (clear logo), and `user_square_art_url` (square art). A picture that was chosen or uploaded is a URL such as `upload://posters/<hash>`. A picture that was cleared holds an empty text, and a picture that was never set can hold an empty text or `NULL`.

- The text and number fields that the Plex editor shows (`summary`, `studio`, `tagline`, `content_rating`, `audience_rating`, `rating`) are columns of `metadata_items`. An empty text field holds an empty text or `NULL`, and an empty number field holds `NULL`. The tag fields (mood, style, label, format, subformat, collection, country, and similar) are rows of `taggings` joined to `tags` by the tag type. The text columns `tags_collection` and `tags_country` hold a copy of the names, separated by `|`.

- The images are files on the NAS, not in the database. An album row has a `hash`. Its files are under `Metadata/Albums/<first character of hash>/<rest of hash>.bundle/Contents/`. For an album with a poster, the folders `com.plexapp.agents.localmedia/posters`, `_stored/posters`, and `_combined/posters` each hold the image. For an album without a poster they hold no image.

- The database holds only the URL of the selected picture. A picture that is not selected has no row and no reference in either database (every readable table was searched for the file names of the pictures of two movie items; the full-text and `spellfix` tables were not read).

- The files of a movie item are in two bundles. Folder paths here are relative to the `Plex Media Server` folder. The item bundle is named by `metadata_items.hash`: `Metadata/Movies/<first character>/<rest>.bundle`. The media bundle is named by `media_parts.hash`: `Media/localhost/<first character>/<rest>.bundle`.

    | Folder in the bundle | Holds | URL in `user_thumb_url` or `user_art_url` |
    |---|---|---|
    | Item bundle, `Uploads/posters/` | Uploaded posters. The file name is the SHA-1 of the file. | `upload://posters/<name>` |
    | Item bundle, `Contents/<agent>/posters/` and `art/` | Pictures that the agent downloaded | |
    | Item bundle, `Contents/_stored/posters/` and `art/` | A second copy of the downloaded pictures, named `<agent>_<name>` | |
    | Item bundle, `Contents/_combined/posters/` and `art/` | Relative symbolic links into `_stored` | `metadata://posters/<agent>_<name>`, `metadata://art/<agent>_<name>` |
    | Media bundle, `Contents/Thumbnails/thumb1.jpg` and `Contents/Art/art1.jpg` | A poster and a background taken from the video | `media://<first character>/<rest>.bundle/Contents/Art/art1.jpg` (seen for a background) |

- The files `Contents/<agent>/Info.xml` and `Contents/_combined/Info.xml` of the item bundle list the downloaded pictures in the elements `art` and `posters`, with the address each one came from.

- The pictures that Plex offers for an item are the files of this table. On two movie items, the counts of the API lists (`docs/plex-access.md`) equalled the files on disk.

- `Cache/PhotoTranscoder/` holds resized copies of pictures. How a file name there is derived is not known. The copies of the pictures of an item were found by picture content: with each image reduced to 12 by 12 RGB pixels, the copies differed from their source by a mean of under 2 levels (of 255), and the next closest cache file by more than 20.

- `metadata_items.extra_data` holds placeholders that are made from the selected pictures: `pv:thumbBlurHash`, `pv:artBlurHash`, `pv:blurHashesChangedAt`, the four colors `pv:ultraBlurTopLeft`, `pv:ultraBlurTopRight`, `pv:ultraBlurBottomLeft`, and `pv:ultraBlurBottomRight`, and `pv:ultraBlurChangestamp`. The key `url` of the same column repeats them. They stay after the pictures are cleared and their files are deleted (tested).

- The server log has a line for each uploaded poster (`POST /library/metadata/{id}/posters`) with the address of the client.

### 4.9 Play history

- `metadata_item_views` has one row per completed play. It copies the artist, album, and track titles, so it does not depend on the item. It has the account, library, device, and `viewed_at`. It can have rows for libraries that no longer exist.

- `metadata_item_settings` has one row per account and item, with `view_count`, `last_viewed_at`, `skip_count`, and `last_skipped_at`.

- `play_queues`, `play_queue_items`, and `play_queue_generators` hold the queues that clients create. A queue has an account and a `client_identifier`.

- `devices` has one row per client that connected. Sonos speakers have an identifier that starts with `sonos-` and an empty name.

- `statistics_media`, `statistics_bandwidth`, and `activities` are counters and logs.

- `metadata_item_settings` and `metadata_item_views` point at an item by its `guid` text, not by its row id. The `guid` of an artist row is `com.plexapp.agents.none://<its own row id>?lang=<language>`, of an album row the same with its own row id, and of a track row it contains the row id of its album (section 4.2). A library that is made again gets new row ids and therefore new guids, so the play state of the old rows no longer finds an item (tested by reading a copy of the database; the made-again library itself is not yet tested).
- The ids of `metadata_items`, `media_items`, `media_parts`, `media_streams`, `tags`, `taggings`, `metadata_item_settings`, and `metadata_item_views` are `AUTOINCREMENT`, and `sqlite_sequence` holds the largest id ever used. A new row never gets the id, and so never the `guid`, of a removed row. The play state of a removed row is therefore left without an item. It is never assigned to another track.
- Plex does not delete `metadata_item_settings` and `metadata_item_views` rows whose `guid` matches no item. They stay in the database.
- `metadata_item_views` copies the artist title (`grandparent_title`), the album title (`parent_title`), the track title, the track number (`index`), the disc number (`parent_index`), and the artist `guid` (`grandparent_guid`). A play can be linked to a track by these names when its `guid` no longer matches.
- `media_items.metadata_item_id` and `taggings.metadata_item_id` point at the row id of an item. `tags` has no `metadata_item_id` for the genre tags of tracks and albums. `play_queue_items.metadata_item_id` points at the row id of an item. The smart playlists (type 15 rows without a library, with a `uri` that has a library section and a filter) point at the section, not at item ids.
- The blobs database holds one blob for each `media_stream` row of a music file (`linked_type` `media_stream`, `linked_id` the row id of the stream). A rebuilt library has new stream rows, so the old blobs have no stream. What the blobs hold, and whether Plex makes them again, is not tested.

### 4.10 Recent plays

- `metadata_item_settings.last_viewed_at` is set per account and track. It is set for tracks that were played to the end and for a track that was stopped early.

- A track that was stopped early has `view_count` 0 and a `view_offset` above 0. It has no row in `metadata_item_views`, because that table only has rows for completed plays.

- `play_queues` has a row for each queue that a client made. Queue rows have no list of albums, only `play_queue_items`.

- Sonos plays are recorded under the device identifier of the speaker.

### 4.11 Text columns and the search index

- The title columns that feed the search index (`title`, `title_sort`, and `original_title`) hold an empty text when they have no value, never `NULL`. In Plex's backup of 2026-12-18 no row of `metadata_items` (265,652) held `NULL` in any of the three, and 215,916 music rows held an empty `original_title`. Plex's search tokenizer fails on a `NULL` in these columns, so a write must use an empty text (tested with Plex's SQLite program).

- The text of the search index (`fts4_metadata_titles_icu`) is not a copy of the title columns. Plex's scanner adds more text to it, such as the names of the artist and the album, so 241,713 rows of an untouched library database differ from their title columns. A check of the search index can test only that every item has an entry and that every entry has an item.

### 4.12 The settings of a library

- `library_sections.user_fields` holds the settings of a library as JSON text. The keys that start with `pr:` are the settings that the owner chooses (for a music library: `pr:albumPosters`, `pr:albumReviews`, `pr:albumSort`, `pr:artistBios`, `pr:augmentWithSharedContent`, `pr:genres`, `pr:popularTracks`, and `pr:respectTags`). The keys that start with `pv:` are values that Plex keeps for itself (`pv:lastBlurHashChangedAt` and `pv:lastUltraBlurChangedAt`). The key `url` repeats every key in one text.

- Plex changes the `pv:` values itself. After a scan of section 10 on the test server, `pv:lastBlurHashChangedAt` of that section had a new value (tested).

- Plex also changes `metadata_items.updated_at` of some rows of other libraries when it starts. In a full run on the test server, `updated_at` of one row of section 14 (a library that the run does not touch) changed between the repair and the stop after the server's start (tested; the other columns of the row stayed the same). In another run, a start of the test server changed four columns of section 14: `updated_at`, `index`, and `extra_data` of a collection row (the child count in `extra_data` went from 41 to 38), and `absolute_index` of 3 other rows (from `NULL` to 1) (tested, compared with Plex's own backup of 2026-12-18, the input of the run). So a check that another library stayed the same must read the file before Plex starts on it.

