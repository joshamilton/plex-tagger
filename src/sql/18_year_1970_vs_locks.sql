-- Albums by year 1970 or not, and by whether user_fields locks field 13 or 14.
SELECT library_section_id,
       CASE WHEN year = 1970 THEN 'year 1970' WHEN year IS NULL THEN 'year null' ELSE 'other year' END AS album_year,
       CASE WHEN user_fields LIKE '%13%' THEN 'locks 13' ELSE 'no lock 13' END AS lock_13,
       CASE WHEN user_fields LIKE '%14%' THEN 'locks 14' ELSE 'no lock 14' END AS lock_14,
       COUNT(*) AS albums
FROM metadata_items WHERE metadata_type = 9 AND library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4;
