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

## Access

Each file downloads from `{DATA_URL}/{{path}}`.
`iso3/{{iso3}}/` holds one country's layers and `global/adm{{n}}-{{geom}}/` holds
one level worldwide. GeoParquet and PMTiles support HTTP range requests, so tools
can read them in place.

```sh
curl -O {DATA_URL}/iso3/ken/adm2_polygons.parquet
```

DuckDB fetches only the columns and row groups a query needs. This query returns
the 290 admin 2 units of Kenya:

```sql
INSTALL spatial;
LOAD spatial;
SELECT adm2_pcode, adm2_name, geometry
FROM '{DATA_URL}/global/adm2-polygons/adm2_polygons.parquet'
WHERE adm0_pcode = 'KEN';
```

The Source Cooperative S3 endpoint lists files, so one query can read every country:

```sql
CREATE SECRET sc (
    TYPE s3, PROVIDER config, ENDPOINT 'data.source.coop',
    URL_STYLE 'path', REGION 'us-west-2'
);
SELECT * FROM read_parquet(
    's3://fieldmaps/subnational/iso3/*/adm1_polygons.parquet', union_by_name = true
);
```

The `.pmtiles` file beside each GeoParquet streams map tiles the same way."""
)
