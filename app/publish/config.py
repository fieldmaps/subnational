"""Configuration constants for publishing to the portolan catalog."""

CATALOG_ID = "subnational"
CATALOG_URL = "https://source.coop/fieldmaps/subnational"
DATA_URL = "https://data.source.coop/fieldmaps/subnational"
INTERNATIONAL_URL = "https://source.coop/fieldmaps/international"
CONTACT = {"name": "Maxym Malynowsky", "email": "fieldmaps@maxmalynowsky.com"}
HOST = {
    "name": "FieldMaps",
    "roles": ["processor", "host"],
    "url": "https://fieldmaps.io",
}

# PMTiles max zoom; tylertoo "auto" stops at z7 for adm3, too coarse to inspect units.
PMTILES_MAX_ZOOM = 12
CATALOG_TITLE = "FieldMaps Subnational Administrative Boundaries"
CATALOG_DESCRIPTION = (
    "Edge-matched admin level 1+ boundaries for every country and territory, "
    "always in the humanitarian world view, which groups disputed and autonomous "
    "areas with a neighbouring area. Built from the source picked for each "
    "location by the OCHA COD-AB site (source.coop/hdx/cod-site), clipped to the "
    f"OSM-based humanitarian admin 0 polygons of {INTERNATIONAL_URL}."
    f"""

## Download

Every file has a direct URL: {DATA_URL}/{{path}}

- One country: `iso3/{{iso3}}/adm2_polygons.parquet`
- One level worldwide: `global/adm2-polygons/adm2_polygons.parquet`

```sh
curl -O {DATA_URL}/iso3/ken/adm2_polygons.parquet
```

## Query in place

DuckDB fetches only the columns and row groups a query needs over HTTP range requests:

```sql
LOAD spatial;
SELECT * FROM '{DATA_URL}/global/adm2-polygons/adm2_polygons.parquet'
WHERE adm0_pcode = 'KEN';
```

The `.pmtiles` file beside each GeoParquet streams map tiles the same way."""
)
