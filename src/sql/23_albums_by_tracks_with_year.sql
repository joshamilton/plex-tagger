-- Albums by how many of their tracks have a year: none, all, or some.
SELECT CASE WHEN with_year = 0 THEN 'no track has a year' WHEN with_year = n THEN 'all tracks have a year' ELSE 'some tracks have a year' END AS album_kind,
       COUNT(*) AS albums, SUM(n) AS tracks, SUM(n - with_year) AS tracks_without_year, MIN(title) AS example_album
FROM (SELECT al.id, al.title, COUNT(t.id) AS n, SUM(t.year IS NOT NULL) AS with_year
      FROM metadata_items al JOIN metadata_items t ON t.parent_id = al.id AND t.metadata_type = 10
      WHERE al.metadata_type = 9 AND al.library_section_id IN (SELECT DISTINCT library_section_id FROM metadata_items WHERE metadata_type = 8) GROUP BY al.id)
GROUP BY 1 ORDER BY 1;
