-- Poster/background URLs and fields that should be empty, counted per music library and item type.
SELECT library_section_id, metadata_type, COUNT(*) AS items,
       SUM(user_thumb_url IS NOT NULL AND user_thumb_url <> '') AS with_user_thumb_url,
       SUM(user_art_url IS NOT NULL AND user_art_url <> '') AS with_user_art_url,
       SUM(user_music_url IS NOT NULL AND user_music_url <> '') AS with_user_music_url,
       SUM(summary IS NOT NULL AND summary <> '') AS with_summary,
       SUM(studio IS NOT NULL AND studio <> '') AS with_studio,
       SUM(rating IS NOT NULL) AS with_rating,
       SUM(tags_collection IS NOT NULL AND tags_collection <> '') AS with_tags_collection,
       SUM(tags_country IS NOT NULL AND tags_country <> '') AS with_tags_country,
       SUM(original_title IS NOT NULL AND original_title <> '') AS with_original_title,
       MIN(CASE WHEN user_thumb_url <> '' THEN user_thumb_url END) AS example_thumb_url
FROM metadata_items WHERE library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8)
GROUP BY 1, 2 ORDER BY 1, 2;
