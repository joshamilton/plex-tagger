-- How album originally_available_at is stored, per music library. Expected: midnight UTC on January 1 of the year.
SELECT library_section_id,
  CASE WHEN originally_available_at IS NULL THEN '1 null'
       WHEN originally_available_at = 0 THEN '2 zero'
       WHEN ABS(originally_available_at) < 86400 THEN '3 small number (under one day of seconds)'
       WHEN strftime('%m-%d %H:%M:%S', originally_available_at, 'unixepoch') = '01-01 00:00:00' THEN '4 January 1, midnight UTC'
       ELSE '5 other' END AS stored_as,
  CASE WHEN year IS NULL THEN 'year null'
       WHEN CAST(strftime('%Y', originally_available_at, 'unixepoch') AS INTEGER) = year THEN 'year matches date' ELSE 'year differs from date' END AS year_check,
  COUNT(*) AS albums, MIN(year) AS min_year, MAX(year) AS max_year
FROM metadata_items
WHERE metadata_type = 9 AND library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
