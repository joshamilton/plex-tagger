-- Tracks of one album that has track numbers repeated (two discs): index and absolute_index side by side.
SELECT al.title AS album, t.id, t."index", t.absolute_index, t.title
FROM metadata_items t JOIN metadata_items al ON al.id = t.parent_id
WHERE t.metadata_type = 10 AND t.library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8) AND t.absolute_index IS NOT NULL AND t.parent_id IN
  (SELECT parent_id FROM metadata_items WHERE metadata_type = 10 AND library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8) AND absolute_index IS NOT NULL
   GROUP BY parent_id HAVING COUNT(*) > 1 AND MAX("index") > 1 AND COUNT(DISTINCT absolute_index) < COUNT(*) LIMIT 1)
ORDER BY t.absolute_index, t."index";
