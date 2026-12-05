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

Every file downloads from `{DATA_URL}/{{path}}`.
Each `iso3/{{iso3}}/` folder holds one country's layers. Each
`global/adm{{n}}-{{geom}}/` folder holds the whole world at level n: polygons of that
level, and points and lines of every level up to n. GeoParquet
and PMTiles files answer HTTP range requests. Most tools read them in place
without a full download.

```sh
curl -O {DATA_URL}/iso3/ken/adm2_polygons.parquet
```

DuckDB fetches only the columns and row groups a query needs. This query returns
the admin 2 units of Kenya:

```sql
INSTALL spatial;
LOAD spatial;
SELECT adm2_pcode, adm2_name, geometry
FROM '{DATA_URL}/global/adm2-polygons/adm2_polygons.parquet'
WHERE adm0_pcode = 'KEN';
```

To read every country in one query, list the files through the Source Cooperative
S3 endpoint:

```sql
CREATE SECRET sc (
    TYPE s3, PROVIDER config, ENDPOINT 'data.source.coop',
    URL_STYLE 'path', REGION 'us-west-2'
);
SELECT * FROM read_parquet(
    's3://fieldmaps/subnational/iso3/*/adm1_polygons.parquet', union_by_name = true
);
```

Map viewers read the `.pmtiles` file beside each GeoParquet over range requests
too."""
)
