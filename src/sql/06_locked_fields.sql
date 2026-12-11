-- Locked fields: distinct user_fields values by metadata type in the music libraries.
SELECT library_section_id, metadata_type, user_fields, COUNT(*) AS rows
FROM metadata_items WHERE library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY 1, 2, 3 ORDER BY 1, 2, rows DESC;
