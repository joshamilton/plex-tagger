-- For music items: how many have text in tags_genre, and how many have genre taggings (tag_type 1 = genre, to confirm in query 12).
SELECT mi.library_section_id, mi.metadata_type,
       COUNT(*) AS items,
       SUM(mi.tags_genre IS NOT NULL AND mi.tags_genre <> '') AS with_tags_genre_text,
       SUM(EXISTS (SELECT 1 FROM taggings tg JOIN tags t ON t.id = tg.tag_id WHERE tg.metadata_item_id = mi.id AND t.tag_type = 1)) AS with_genre_tagging,
       SUM(mi.tags_genre LIKE '%|%') AS tags_genre_has_separator
FROM metadata_items mi
WHERE mi.library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY 1, 2 ORDER BY 1, 2;
