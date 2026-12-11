-- Rows per library and metadata_type. In the music libraries: 8 = artist, 9 = album, 10 = track (to confirm).
SELECT mi.library_section_id, ls.name AS library, mi.metadata_type, COUNT(*) AS rows,
       SUM(mi.deleted_at IS NOT NULL) AS deleted_rows
FROM metadata_items mi
LEFT JOIN library_sections ls ON ls.id = mi.library_section_id
GROUP BY mi.library_section_id, mi.metadata_type
ORDER BY mi.library_section_id, mi.metadata_type;
