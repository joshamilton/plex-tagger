-- For duplicate album groups in the music libraries: do the rows of a group hold tracks from the same folder?
WITH groups AS (
  SELECT parent_id, title FROM metadata_items
  WHERE metadata_type = 9 AND library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8) GROUP BY parent_id, title HAVING COUNT(*) > 1),
row_folders AS (
  SELECT g.parent_id, g.title, al.id AS album_id, COUNT(t.id) AS tracks, MIN(mp.directory_id) AS min_folder, MAX(mp.directory_id) AS max_folder
  FROM groups g
  JOIN metadata_items al ON al.parent_id = g.parent_id AND al.title = g.title AND al.metadata_type = 9 AND al.library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
  LEFT JOIN metadata_items t ON t.parent_id = al.id AND t.metadata_type = 10
  LEFT JOIN media_items m ON m.metadata_item_id = t.id
  LEFT JOIN media_parts mp ON mp.media_item_id = m.id
  GROUP BY g.parent_id, g.title, al.id),
group_folders AS (
  SELECT parent_id, title, COUNT(*) AS rows_in_group, SUM(tracks = 0) AS rows_without_tracks,
         COUNT(DISTINCT CASE WHEN tracks > 0 THEN min_folder END) AS folders_min,
         MIN(CASE WHEN tracks > 0 THEN min_folder END) AS lowest, MAX(CASE WHEN tracks > 0 THEN max_folder END) AS highest
  FROM row_folders GROUP BY parent_id, title)
SELECT CASE WHEN rows_without_tracks = rows_in_group THEN 'no row has tracks'
            WHEN lowest = highest THEN 'all tracks in one folder'
            ELSE 'tracks in more than one folder' END AS group_kind,
       COUNT(*) AS groups, SUM(rows_in_group) AS rows, SUM(rows_without_tracks) AS rows_without_tracks
FROM group_folders GROUP BY 1;
