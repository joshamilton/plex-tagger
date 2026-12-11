-- Tracks by month added: how many have a year, how many do not.
SELECT strftime('%Y-%m', added_at, 'unixepoch') AS month_added, COUNT(*) AS tracks,
       SUM(year IS NULL) AS year_null, SUM(year IS NOT NULL) AS year_set,
       SUM(year IS NOT NULL AND year = CAST(strftime('%Y', added_at, 'unixepoch') AS INTEGER)) AS year_equals_added_year
FROM metadata_items WHERE metadata_type = 10 AND library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY 1 ORDER BY 1 DESC LIMIT 18;
