-- Rows of the tags table by tag_type, with an example, and how many taggings use each type, per music library item type.
SELECT t.tag_type, COUNT(DISTINCT t.id) AS tags, COUNT(tg.id) AS taggings, MIN(t.tag) AS example_tag,
       group_concat(DISTINCT mi.metadata_type) AS tagged_metadata_types, group_concat(DISTINCT mi.library_section_id) AS libraries
FROM tags t
LEFT JOIN taggings tg ON tg.tag_id = t.id
LEFT JOIN metadata_items mi ON mi.id = tg.metadata_item_id
GROUP BY t.tag_type ORDER BY t.tag_type;
