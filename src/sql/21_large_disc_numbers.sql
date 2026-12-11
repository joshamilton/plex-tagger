-- Tracks whose absolute_index (likely the disc number) is above 20, with the album and file name.
SELECT t.library_section_id, t.absolute_index, COUNT(*) AS tracks, MIN(al.title) AS example_album, MIN(t.title) AS example_track
FROM metadata_items t JOIN metadata_items al ON al.id = t.parent_id
WHERE t.metadata_type = 10 AND t.library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8) AND t.absolute_index > 20
GROUP BY 1, 2 ORDER BY 1, 3 DESC;
