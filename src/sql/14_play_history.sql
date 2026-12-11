-- Listening history in music libraries: metadata_item_views rows (one per play) by account, library, and year.
SELECT v.account_id, a.name AS account, v.library_section_id, v.metadata_type, strftime('%Y', v.viewed_at, 'unixepoch') AS viewed_year,
       COUNT(*) AS plays, MIN(date(v.viewed_at, 'unixepoch')) AS first_play, MAX(date(v.viewed_at, 'unixepoch')) AS last_play,
       COUNT(DISTINCT v.device_id) AS devices
FROM metadata_item_views v LEFT JOIN accounts a ON a.id = v.account_id
GROUP BY 1, 2, 3, 4, 5 ORDER BY 1, 3, 4, 5;
