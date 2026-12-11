-- The libraries (sections), their type code, and how many rows of each metadata type they hold.
SELECT ls.id, ls.name, ls.section_type, ls.agent, ls.scanner, ls.created_at, ls.scanned_at,
       (SELECT group_concat(root_path, ' | ') FROM section_locations sl WHERE sl.library_section_id = ls.id) AS root_paths,
       (SELECT COUNT(*) FROM metadata_items mi WHERE mi.library_section_id = ls.id) AS metadata_item_rows
FROM library_sections ls
ORDER BY ls.id;
