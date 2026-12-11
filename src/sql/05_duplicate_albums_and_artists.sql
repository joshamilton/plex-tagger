-- Albums with more than one row under the same artist row and title, and artists with more than one row in a library with the same title.
SELECT 'album' AS kind, library_section_id, parent_id AS parent_or_null, title, COUNT(*) AS rows,
       group_concat(id) AS ids, group_concat(media_item_count) AS media_item_counts
FROM metadata_items WHERE metadata_type = 9 AND library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY library_section_id, parent_id, title HAVING COUNT(*) > 1
UNION ALL
SELECT 'artist', library_section_id, NULL, title, COUNT(*), group_concat(id), group_concat(media_item_count)
FROM metadata_items WHERE metadata_type = 8 AND library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY library_section_id, title HAVING COUNT(*) > 1
ORDER BY 1, 2, 4;
