# subnational

Pipeline that edge-matches OCHA cod-app's picked admin boundaries to the FieldMaps humanitarian ADM0 and publishes them.

## Pipeline Stages

```text
app/_01_build/   → pull catalog/ (PORTOLAN_REMOTE) and cod-app's picks; per world-view iso3 in parallel, edge-mosaic its picks to its ADM0 parent rows with their originals and package them; then write catalog/iso3/{iso3}/adm{n}_polygons.parquet, adm_points.parquet and adm_lines.parquet, and their union per level catalog/global/adm{n}-{geom}/adm{n}_{geom}.parquet (geom = polygons, points, lines; mirrors the international catalog's adm0-{geom} collections)
app/_02_export/  → tile and register the catalog/iso3/ and catalog/global/ collections with portolan (--push uploads)
app/sources.py   → locate or download cod-app's source/ layers and source_metadata, conform and split them by clip part
app/publish/     → shared portolan helpers (tiling, metadata, add, readme/check, push)
```

Entry point: `uv run -m app` (all stages). Single stage: `uv run -m app --step build` (or `export`); also honors `STEP` env var.

## Sources

OCHA-DAP/cod-app picks one source per location and publishes it in the cod-site catalog (`COD_APP_URL`, `https://data.source.coop/hdx/cod-site`). `COD_APP_CATALOG` (default `../../OCHA-DAP/cod-app/catalog`) is read when its `source/` holds every picked location; otherwise the build downloads both into `tmp/cod-app/`, listing locations from the picked rows. This repo never writes to that catalog.

- `source/{iso3}/{iso3}_original.parquet`: the pick cleaned and coded to the COD-AB Specification; `{iso3}_extended.parquet`: the same units extended past coastlines and borders, not edge-matched. Columns `adm{n}_{pcode,name,name1..3,type,srcid}` for n = depth..0, `lang..lang3`, geometry. A location with no pick has no folder and is ADM0 fill.
- `explorer/reference/source_metadata/source_metadata.parquet`: one row per (`source`, `iso3`), read where `picked`: `producer`, `publisher`, `licence`, `licence_url`, `notice`, `url`, `valid_from`, `updated`.
- A location's depth is its original's deepest `adm{n}_pcode` column.
- Multi-part `PARTS` (`app/config.py`) iso3s (geo, srb) are split by ADM0 clip part: `split_extended` assigns each of the original's units to the clip part it overlaps most, extends each part with topo-tools `edge_extend`, and `conform_extended` writes it as a clean coverage (`topo_detect`, then on any defect each unit part lying wholly inside another unit is cut from the enclosing unit and `topo_clean` runs) to `tmp/build/inputs/{part}_extended.parquet`.

`archive/` (gitignored, never read) holds frozen copies of each earlier source's layers per iso3 as `archive/{src}/{base}/`.

## Catalog and Schema

`catalog/` is the portolan catalog published to `source.coop/fieldmaps/subnational` and the source of truth: `iso3/{iso3}/` holds the edge-matched layers of one world-view iso3 (`iso3` of `parent.parquet`): `adm{n}_polygons` for levels 1 to 4, `adm_points` and `adm_lines` with every level. `global/adm{n}-{geom}/` holds their union per level, one collection per layer: polygons of level n, points and lines with `level` <= n. A layer with no rows is not written. Column names stay within 10 characters for Shapefile export.

- `adm{n}_polygons`: `adm{k}_{pcode,name,name1..3,type,srcid}` for k = n..0, `version` (1), `updated` (null), `valid_from` (the pick's `valid_from`), `valid_to`, `lang..lang3`, the pick's `source, producer, publisher, licence, url`, the 15 world-view columns of the international ADM0 (`isonum` .. `wld_notes`), `area_sqkm` (Equal Earth), `level` (the deepest real level a unit represents: its source depth up to n, the coarsest level k whose `adm{k}_pcode` every deeper pcode repeats for a unit cod-app copied down, 0 for an ADM0 fill) and geometry. `adm{n}_pcode` is cod-app's P-code as served; ADM0 fill units take their clip part's `adm0_src` (`JAM_2`, `XKA`) at every level.
- `adm_points` / `adm{n}_points`: `pcode, name..name3, type, srcid, level`, geometry. One point per unit at its own `level`, never a copied-down unit; an ADM0 fill once at `level` 0.
- `adm_lines` / `adm{n}_lines`: `a_`/`b_` `pcode, name..name3, type, srcid` labelled at the line's own level, `a_iso3`/`b_iso3` (world-view iso3 of each side), `level` (each line once at the coarsest level it bounds), geometry.

Points and lines are lean and pair with the international ADM0 layers for country columns, coastlines and borders. Polygons lie within the international ADM0 except for whole source units on land it lacks, such as small islands. An island part of a kept unit outside the ADM0 is clipped away.

## Build

Every build is full: `app/_01_build/` runs one job per world-view iso3 (`WORKERS` x `THREADS` in `app/_01_build/config.py`, largest inputs first), each working in `tmp/build/iso3/{iso3}/`:

- `stage` writes each input key's layer padded to every level up to `MAX_LVL`, so `fill_schema` copies its deepest level down, with its provenance and an internal per-row `src_lvl` that the merge turns into `level`.
- `edge_mosaic` clips the code's keys to its parent rows of `tmp/build/parent.parquet` with only their originals, filling parts no key covers from `ADM0_FILL`. `_add_back` then appends each deepest-level original unit that the mosaic dropped and that touches no parent row, in its source geometry with its key's world-view columns (a multi-part base's unit goes to its nearest part), so polygons reach past the ADM0 only at land it lacks. Then `package(min_level=1)` writes `admin{n}`, `points` and `lines`, coded by `adm{n}_pcode`. A key whose original has one unit is not an input, a key with no parent row raises, and a code with no input key goes through `schema_fill` and `package` alone. A code with several `adm0_pcode` values gets its lines from `package_lines` on a copy with one `adm0_pcode`, so edges between parts are lines at their adm1..4 level.

`_01c_merge.py` writes each code's layers, deleting any with no rows, then their union per level to `tmp/build/global/`, all in Hilbert order (the code's layers in 8 MB row groups, `ISO3_PARQUET_OPTS`), and raises unless every global level has every expected column and per-code lines have `adm_lvl` 1..`MAX_LVL`. Null or repeated polygon and point pcodes, polygons of `level` 0 or n with no point and points with no polygon are logged and written to `tmp/build/issues/pcode_issues.parquet` (`level, kind, build_iso3, pcode`). So is each deepest-level original unit with no polygon, as `unit dropped` with the iso3s of the ADM0 rows it lies in as `build_iso3`; one that lies in none raises. `package` dissolves each coarser level by `adm{n}_pcode`, so a code's units sharing a pcode, or with a null one, form one unit there. It then merges the issues and validation summaries into `tmp/build/issues/`, moves the layers into `catalog/global/` and `catalog/iso3/{iso3}/` (`portolan rm` on codes and layers not built), and deletes `tmp/build/iso3/`.

ADM0 clip layers: `https://data.source.coop/fieldmaps/international` (or the local `../international/catalog`). The clip is the humanitarian ADM0 with each `CLIP_PARTS` parent (`app/adm0.py`) replaced by its disaggregated parts, renamed `{ISO3}_{n}`. An input key matching a part covers that part; otherwise every part of its iso3 merges under the key.

The export step takes licence terms from `source_metadata` only: a source's licence is its STAC `license` when `licence_url` is that id's SPDX page, else `other` linking to `licence_url`, and each source's `notice` is appended to every iso3 collection holding it.

## Key Constraints

- No PostgreSQL, no PostGIS, no Docker database service.
- Use DuckDB (`ST_Read`, `COPY ... PARQUET_OPTS`) for reading and writing geodata; `gdal vector` only where DuckDB can't.
- `catalog/.portolan/config.yaml` sets `add_bbox: false` and `sort: none` so `portolan add` keeps files as written, and `pmtiles.max_zoom: 12`.
- portolan-cli and tylertoo are project dependencies (`uv sync`). `tile_collection` in `app/publish/utils.py` tiles each non-empty `<stem>.parquet` as `<stem>.pmtiles` with tylertoo (max zoom 12), and `portolan add` (no `--pmtiles`) registers the existing tiles.
- `app/publish/fieldmaps_publish.py` runs portolan with the repo-root `.env` loaded, and `--push` goes through its `push()`, which runs `aws s3 sync` with the repo-root `aws.config` (AWS CLI on PATH), `versions.json` last, and raises if any upload fails. Keep it identical to the copies in fieldmaps/international, OCHA-DAP/cod-app and OCHA-DAP/adm0-app.
- DuckDB built-in GDAL (`FORMAT GDAL`) handles GPKG/GDB/XLSX export.

## DuckDB Patterns

```python
conn = duckdb.connect()
conn.execute("LOAD spatial;")

# Read GeoParquet
conn.execute(f"CREATE TABLE src AS SELECT * FROM read_parquet('{path}')")

# Glob-merge (union_by_name handles column differences)
conn.execute(
    f"CREATE TABLE merged AS SELECT * FROM read_parquet('{dir}/*.parquet', union_by_name=true)"
)

# Write GeoParquet (PARQUET_OPTS defined in app/config.py)
PARQUET_OPTS = "(COMPRESSION ZSTD, COMPRESSION_LEVEL 15, GEOPARQUET_VERSION V2, ROW_GROUP_SIZE_BYTES '32MB')"
conn.execute(f"COPY (SELECT * FROM t) TO '{dest}' {PARQUET_OPTS}")

# Export GPKG/GDB/XLSX via DuckDB's built-in GDAL
conn.execute(f"COPY (SELECT * FROM src) TO '{dest}' (FORMAT GDAL, DRIVER 'GPKG')")
```

## Development Commands

```bash
uv sync
uv run -m app
uv run -m app --step build
uv run -m app --step export --force-pmtiles   # rebuild every PMTiles after tiling settings change
uv run ruff check && uv run ruff format
```

## Editing Notes

A PostToolUse ruff hook runs automatically after every file write or edit. Because ruff removes unused imports immediately, **always include the usage of a new import in the same Edit/Write call** — never add imports in one edit and their usage in a follow-up edit, or ruff will strip them between the two calls.
