-- Where is the disc number? Distribution of index and absolute_index for tracks, and one multi-disc example.
SELECT library_section_id, COUNT(*) AS tracks, SUM(absolute_index IS NOT NULL) AS with_absolute_index,
       MIN(absolute_index) AS min_absolute_index, MAX(absolute_index) AS max_absolute_index, MAX("index") AS max_index
FROM metadata_items WHERE metadata_type = 10 AND library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8) GROUP BY 1;
