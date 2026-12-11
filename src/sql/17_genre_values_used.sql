-- Every genre tag (tag_type 1) used by music artists and albums, with the number of items that use it.
SELECT t.tag AS genre, mi.library_section_id, mi.metadata_type, COUNT(*) AS items
FROM tags t JOIN taggings tg ON tg.tag_id = t.id JOIN metadata_items mi ON mi.id = tg.metadata_item_id
WHERE t.tag_type = 1 AND mi.library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
