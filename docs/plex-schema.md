# Plex database findings

This document describes how the Plex databases hold the metadata of music libraries: which tables and columns exist, what they contain, and how they link. The findings come from a copy of the live databases. Every statement was shown by a query on the copy.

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

## 4. Details by topic

### 4.1 Album dates

- An album date is stored in `originally_available_at`. The usual value is midnight UTC on January 1 of the year.

- The exception is for albums with year `1970`, which Plex stores as 0.

### 4.2 Duplicate rows

- A duplicate artist group is two or more rows with the same library and `title`.

- A duplicate album group is two or more rows with the same library, the same artist row (`parent_id`), and the same `title`.

- The tracks of one album can be split between the rows of a duplicate group, so that each row holds some of the tracks.

- The tracks of a duplicate album group can be in the same folder or in more than one folder.

- The `guid` of an album row contains its own row id, so it does not identify duplicates.

### 4.3 Track dates

- A track has its own `year` and `originally_available_at`. They are not copied from the album.

- A track can hold the date it was added: its `year` equals the year of `added_at`, and its `originally_available_at` is on the day of `added_at` (the same second, moved by a whole number of hours).

- A track can have no year and no date, or a year and no date, or a date and no year.

- The album `added_at`, `created_at`, and `updated_at` are separate from the album `year`.

### 4.4 Locks

`user_fields` holds the locked fields of an item. It is empty when no field is locked. A locked item has text such as `lockedFields=13|14`, with the lock numbers separated by `|`.

### 4.5 Sort titles

`title_sort` is filled for all music items. Plex removes a leading article or an opening quote, and replaces accented letters with plain letters, so the sort title can differ from `title`.

### 4.6 Genres

- A genre is a row in `tags` (`tag_type` 1) joined to the item by `taggings`. The items with genres are artists and albums only. Tracks have none.

- `metadata_items.tags_genre` is a text copy of the genres, separated by `|`. For an artist it can list fewer genres than the taggings.

- `tags_genre` can be empty for an item that has genre taggings.

### 4.7 Track artist

The track artist is `original_title` of the track row. It can be empty or equal to the album artist.

### 4.8 Artwork

- `user_thumb_url` holds the poster of an item as a URL such as `metadata://posters/com.plexapp.agents.localmedia_...`. `user_art_url` holds the background.

- The images are files on the NAS, not in the database. An album row has a `hash`. Its files are under `Metadata/Albums/<first character of hash>/<rest of hash>.bundle/Contents/`. For an album with a poster, the folders `com.plexapp.agents.localmedia/posters`, `_stored/posters`, and `_combined/posters` each hold the image. For an album without a poster they hold no image.

### 4.9 Play history

- `metadata_item_views` has one row per completed play. It copies the artist, album, and track titles, so it does not depend on the item. It has the account, library, device, and `viewed_at`. It can have rows for libraries that no longer exist.

- `metadata_item_settings` has one row per account and item, with `view_count`, `last_viewed_at`, `skip_count`, and `last_skipped_at`.

- `play_queues`, `play_queue_items`, and `play_queue_generators` hold the queues that clients create. A queue has an account and a `client_identifier`.

- `devices` has one row per client that connected. Sonos speakers have an identifier that starts with `sonos-` and an empty name.

- `statistics_media`, `statistics_bandwidth`, and `activities` are counters and logs.

### 4.10 Recent plays

- `metadata_item_settings.last_viewed_at` is set per account and track. It is set for tracks that were played to the end and for a track that was stopped early.

- A track that was stopped early has `view_count` 0 and a `view_offset` above 0. It has no row in `metadata_item_views`, because that table only has rows for completed plays.

- `play_queues` has a row for each queue that a client made. Queue rows have no list of albums, only `play_queue_items`.

- Sonos plays are recorded under the device identifier of the speaker.
