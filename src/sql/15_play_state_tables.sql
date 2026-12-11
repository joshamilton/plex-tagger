-- Other tables that remember playback: rows and newest dates.
SELECT 'metadata_item_settings (view_count > 0)' AS source, COUNT(*) AS rows, date(MAX(last_viewed_at), 'unixepoch') AS newest FROM metadata_item_settings WHERE view_count > 0
UNION ALL SELECT 'metadata_item_settings (rating not null)', COUNT(*), date(MAX(last_rated_at), 'unixepoch') FROM metadata_item_settings WHERE rating IS NOT NULL
UNION ALL SELECT 'metadata_item_settings (all rows)', COUNT(*), date(MAX(updated_at), 'unixepoch') FROM metadata_item_settings
UNION ALL SELECT 'metadata_item_views', COUNT(*), date(MAX(viewed_at), 'unixepoch') FROM metadata_item_views
UNION ALL SELECT 'play_queues', COUNT(*), date(MAX(updated_at), 'unixepoch') FROM play_queues
UNION ALL SELECT 'play_queue_items', COUNT(*), NULL FROM play_queue_items
UNION ALL SELECT 'play_queue_generators', COUNT(*), NULL FROM play_queue_generators
UNION ALL SELECT 'statistics_media', COUNT(*), date(MAX(at), 'unixepoch') FROM statistics_media
UNION ALL SELECT 'statistics_bandwidth', COUNT(*), date(MAX(at), 'unixepoch') FROM statistics_bandwidth
UNION ALL SELECT 'activities', COUNT(*), date(MAX(started_at)) FROM activities;
