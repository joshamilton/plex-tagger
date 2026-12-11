-- Summary of duplicate album groups (same library, parent artist row, and title) and duplicate artist groups
-- (same library and title): how many groups, how many extra rows, and when the newest row of each group was created.
WITH album_groups AS (
  SELECT 'album' AS kind, library_section_id, COUNT(*) AS rows, MAX(added_at) AS newest_added_at
  FROM metadata_items WHERE metadata_type = 9 AND library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
  GROUP BY library_section_id, parent_id, title HAVING COUNT(*) > 1),
artist_groups AS (
  SELECT 'artist' AS kind, library_section_id, COUNT(*) AS rows, MAX(added_at) AS newest_added_at
  FROM metadata_items WHERE metadata_type = 8 AND library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
  GROUP BY library_section_id, title HAVING COUNT(*) > 1)
SELECT kind, library_section_id, date(newest_added_at, 'unixepoch') AS newest_row_added_on,
       COUNT(*) AS groups, SUM(rows) AS total_rows, MAX(rows) AS max_rows_in_group
FROM (SELECT * FROM album_groups UNION ALL SELECT * FROM artist_groups)
GROUP BY kind, library_section_id, newest_row_added_on ORDER BY kind, library_section_id, groups DESC;
