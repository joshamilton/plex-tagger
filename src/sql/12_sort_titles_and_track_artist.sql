-- Sort titles that differ from the title, and the track-level artist (original_title), per music library and item type.
SELECT library_section_id, metadata_type, COUNT(*) AS items,
       SUM(title_sort IS NOT NULL AND title_sort <> '' AND title_sort <> title) AS title_sort_differs,
       SUM(title_sort IS NULL OR title_sort = '') AS title_sort_empty,
       SUM(original_title IS NOT NULL AND original_title <> '') AS with_original_title,
       MIN(CASE WHEN title_sort <> title AND title_sort <> '' THEN title || '  ->  ' || title_sort END) AS example_sort_difference
FROM metadata_items WHERE library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY 1, 2 ORDER BY 1, 2;
