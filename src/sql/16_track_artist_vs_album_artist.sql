-- Track original_title (the track-level artist) compared with the album artist (grandparent row title), per music library.
SELECT t.library_section_id, COUNT(*) AS tracks,
       SUM(t.original_title IS NOT NULL AND t.original_title <> '') AS with_original_title,
       SUM(t.original_title <> '' AND t.original_title = ar.title) AS same_as_album_artist,
       SUM(t.original_title <> '' AND t.original_title <> ar.title) AS different_from_album_artist,
       MIN(CASE WHEN t.original_title <> '' AND t.original_title <> ar.title THEN ar.title || '  /  ' || t.original_title END) AS example_different
FROM metadata_items t
JOIN metadata_items al ON al.id = t.parent_id
JOIN metadata_items ar ON ar.id = al.parent_id
WHERE t.metadata_type = 10 AND t.library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY 1 ORDER BY 1;
