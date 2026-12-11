-- The 25 newest rows of metadata_item_views for the music libraries, with the device name.
SELECT v.id, a.name AS account, v.library_section_id AS lib, v.grandparent_title AS artist, v.parent_title AS album, v.title AS track,
       datetime(v.viewed_at, 'unixepoch') AS viewed_utc, v.view_type, d.name AS device, d.identifier AS device_identifier
FROM metadata_item_views v LEFT JOIN accounts a ON a.id = v.account_id LEFT JOIN devices d ON d.id = v.device_id
WHERE v.library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8) ORDER BY v.viewed_at DESC, v.id DESC LIMIT 25;
