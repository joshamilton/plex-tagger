-- Tracks compared with their album: is the track year the same as the album year, different, or empty? Same for the date.
SELECT t.library_section_id AS lib,
       CASE WHEN t.year IS NULL THEN 'track year empty' WHEN al.year IS NULL THEN 'album year empty' WHEN t.year = al.year THEN 'same year' ELSE 'different year' END AS year_state,
       CASE WHEN t.originally_available_at IS NULL THEN 'track date empty' WHEN t.originally_available_at = al.originally_available_at THEN 'same date' ELSE 'different date' END AS date_state,
       COUNT(*) AS tracks
FROM metadata_items t JOIN metadata_items al ON al.id = t.parent_id AND al.metadata_type = 9
WHERE t.metadata_type = 10 AND t.library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY 1, 2, 3 ORDER BY 1, 4 DESC;
