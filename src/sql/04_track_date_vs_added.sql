-- Do track year and originally_available_at come from the date the track was added, not from tags?
SELECT library_section_id,
  CASE WHEN year IS NULL THEN 'year null'
       WHEN year = CAST(strftime('%Y', added_at, 'unixepoch') AS INTEGER) THEN 'year = year added' ELSE 'year differs from year added' END AS year_vs_added,
  CASE WHEN originally_available_at IS NULL THEN 'date null'
       WHEN ABS(originally_available_at - added_at) <= 86400 THEN 'date within one day of added_at' ELSE 'date far from added_at' END AS date_vs_added,
  COUNT(*) AS tracks, MIN(year) AS min_year, MAX(year) AS max_year
FROM metadata_items
WHERE metadata_type = 10 AND library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
