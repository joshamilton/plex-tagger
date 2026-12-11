-- Accounts and devices (PlexAmp, Sonos, and other clients) known to the server.
SELECT 'account' AS kind, id, name AS name_or_identifier, NULL AS platform_or_product, created_at AS created, updated_at AS updated FROM accounts
UNION ALL
SELECT 'device', id, name, identifier, created_at, updated_at FROM devices
ORDER BY kind, id;
