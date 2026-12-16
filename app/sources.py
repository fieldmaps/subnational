"""cod-app's picked source layers: locate or download them, conform and split them."""

from functools import cache
from logging import getLogger
from pathlib import Path
from shutil import rmtree

import duckdb
import httpx2
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential
from topo_tools.api import edge_extend, topo_clean, topo_detect

from app.adm0 import adm0_clip_sql
from app.config import (
    COD_APP_CATALOG,
    COD_APP_URL,
    DOWNLOAD_CHUNK_SIZE,
    HTTP_CONNECT_TIMEOUT,
    HTTP_TIMEOUT,
    PARQUET_OPTS,
    TMP_DIR,
)

logger = getLogger(__name__)

# Download target when the local cod-app catalog has no source/ layers.
MIRROR_DIR = TMP_DIR / "cod-app"
TIERS = ("original", "extended")
# One row per (source, iso3); picked marks each location's pick.
METADATA = "explorer/reference/source_metadata/source_metadata.parquet"
# Provenance columns every staged row carries, as named in METADATA.
PROVENANCE = ("source", "producer", "publisher", "licence", "url")
# Licence terms the export reads from METADATA; not carried on the layers.
TERMS = ("licence_url", "notice")
# Latin-script names, preferred when a source leaves adm{n}_name empty.
LATIN = r"[\p{Latin}\p{Common}\p{Inherited}]+"
_LEVEL_COLS = ("pcode", "name", "name1", "name2", "name3", "type", "srcid")
_TAIL = (
    ("version", "INTEGER"),
    ("updated", "DATE"),
    ("valid_from", "DATE"),
    ("valid_to", "DATE"),
    ("lang", "VARCHAR"),
    ("lang1", "VARCHAR"),
    ("lang2", "VARCHAR"),
    ("lang3", "VARCHAR"),
    ("geometry", "GEOMETRY"),
)
# Shifts any part past the antimeridian by 360 degrees and clips at the poles.
CLAMP = """CASE WHEN ST_XMin(geometry) < -180 OR ST_XMax(geometry) > 180
    OR ST_YMin(geometry) < -90 OR ST_YMax(geometry) > 90
    THEN ST_CollectionExtract(ST_Union(ST_Union(
        ST_Intersection(geometry, ST_MakeEnvelope(-180, -90, 180, 90)),
        ST_Affine(ST_Intersection(geometry, ST_MakeEnvelope(180, -90, 540, 90)),
            1, 0, 0, 1, -360, 0)),
        ST_Affine(ST_Intersection(geometry, ST_MakeEnvelope(-540, -90, -180, 90)),
            1, 0, 0, 1, 360, 0)), 3)
    ELSE geometry END"""


@cache
def cod_app_root() -> Path:
    """Return the local cod-app catalog if it holds every pick, else the mirror."""
    meta = COD_APP_CATALOG / METADATA
    if not meta.exists():
        return MIRROR_DIR
    picked = duckdb.sql(f"SELECT lower(iso3) FROM '{meta}' WHERE picked").fetchall()
    have = {
        p.parent.name
        for p in (COD_APP_CATALOG / "source").glob("*/*_extended.parquet")
        if p.with_name(f"{p.parent.name}_original.parquet").exists()
    }
    if missing := {r[0] for r in picked} - have:
        logger.warning(
            "%s lacks %d picked location(s), using %s",
            COD_APP_CATALOG,
            len(missing),
            MIRROR_DIR,
        )
        return MIRROR_DIR
    return COD_APP_CATALOG


def source_dir() -> Path:
    """Return cod-app's source/ folder."""
    return cod_app_root() / "source"


def source_path(tier: str, iso3: str) -> Path:
    """Return source/{iso3}/{iso3}_{tier}.parquet."""
    return source_dir() / iso3 / f"{iso3}_{tier}.parquet"


def metadata_sql() -> str:
    """Return SQL with each picked location's key, valid_from, PROVENANCE and TERMS."""
    keys = sorted(p.parent.name for p in source_dir().glob("*/*_extended.parquet"))
    return f"""
        SELECT lower(iso3) AS key, valid_from::DATE AS valid_from,
               {", ".join(f"{c}::VARCHAR AS {c}" for c in (*PROVENANCE, *TERMS))}
        FROM read_parquet('{cod_app_root() / METADATA}')
        WHERE picked AND list_contains({keys}, lower(iso3))
        ORDER BY key
    """


def depth(conn: duckdb.DuckDBPyConnection, path: Path) -> int:
    """Return the deepest admin level with an adm{n}_pcode column in path."""
    cols = {r[0] for r in conn.execute(f"DESCRIBE FROM '{path}'").fetchall()}
    return max(n for n in range(10) if f"adm{n}_pcode" in cols)


def pull_sources() -> None:
    """Download cod-app's source/ and METADATA into the mirror unless local."""
    if cod_app_root() != MIRROR_DIR:
        logger.info("cod-app sources: %s", source_dir())
        return
    rmtree(MIRROR_DIR, ignore_errors=True)
    download(f"{COD_APP_URL}/{METADATA}", MIRROR_DIR / METADATA)
    url = f"{COD_APP_URL}/source"
    picked = duckdb.sql(
        f"SELECT DISTINCT lower(iso3) FROM '{MIRROR_DIR / METADATA}' WHERE picked"
    ).fetchall()
    iso3s = sorted(r[0] for r in picked)
    for iso3 in iso3s:
        for tier in TIERS:
            name = f"{iso3}_{tier}.parquet"
            download(f"{url}/{iso3}/{name}", MIRROR_DIR / "source" / iso3 / name)
    logger.info("cod-app sources: %d locations from %s", len(iso3s), url)


def one_unit_bases(conn: duckdb.DuckDBPyConnection) -> set[str]:
    """Return the iso3s whose original layer has a single unit."""
    return {
        p.parent.name
        for p in source_dir().glob("*/*_original.parquet")
        if conn.execute(
            "SELECT num_rows FROM parquet_file_metadata(?)", [str(p)]
        ).fetchall()[0][0]
        == 1
    }


def columns(lvl: int) -> list[tuple[str, str]]:
    """Return the ordered (name, type) columns of a level-`lvl` input layer."""
    cols = [(f"adm{n}_{c}", "VARCHAR") for n in range(lvl, -1, -1) for c in _LEVEL_COLS]
    return cols + list(_TAIL)


def conform(
    conn: duckdb.DuckDBPyConnection, select_sql: str, lvl: int, dest: Path
) -> None:
    """Write `select_sql` to dest in the input columns, NULL-filling gaps."""
    have = {row[0] for row in conn.execute(f"DESCRIBE {select_sql}").fetchall()}
    parts = ", ".join(
        f"{CLAMP} AS geometry"
        if c == "geometry"
        else f'CAST({f'"{c}"' if c in have else "NULL"} AS {t}) AS "{c}"'
        for c, t in columns(lvl)
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn.execute(
        f"COPY (SELECT {parts} FROM ({select_sql})) TO '{dest}' {PARQUET_OPTS}"
    )


def conform_extended(
    conn: duckdb.DuckDBPyConnection, select_sql: str, lvl: int, dest: Path
) -> None:
    """Conform an extended layer, then topo_clean it if topo_detect finds defects."""
    conform(conn, select_sql, lvl, dest)
    work = dest.parent / "coverage"
    work.mkdir(parents=True, exist_ok=True)
    issues = work / f"{dest.stem}_issues.parquet"
    topo_detect(dest, issues, threads=4)
    if not conn.execute(f"SELECT count(*) FROM '{issues}'").fetchall()[0][0]:
        return
    logger.warning("%s: coverage defects, cleaning", dest.name)
    cut = work / f"{dest.stem}_cut.parquet"
    _cut_enclaves(conn, dest, cut)
    clean = work / f"{dest.stem}_clean.parquet"
    topo_clean(cut, clean, work / f"{dest.stem}_clean_issues.parquet", threads=4)
    conform(conn, f"SELECT * FROM read_parquet('{clean}')", lvl, dest)


def _cut_enclaves(conn: duckdb.DuckDBPyConnection, src: Path, dest: Path) -> None:
    """Write src with each unit's part lying wholly inside another unit cut from it.

    topo_clean gives such an overlap to the enclosing unit; the cut keeps the exclave.
    """
    conn.execute(f"""--sql
        CREATE OR REPLACE TEMP TABLE _units AS
        SELECT row_number() OVER () AS _rid, * FROM read_parquet('{src}');
        CREATE OR REPLACE TEMP TABLE _cuts AS
        WITH parts AS (
            SELECT _rid, unnest(ST_Dump(geometry)).geom AS p FROM _units
        )
        SELECT o._rid, ST_Union_Agg(a.p) AS g
        FROM parts a
        JOIN parts o
          ON a._rid <> o._rid
         AND ST_Within(a.p, o.p)
         AND NOT ST_Within(o.p, a.p)
        GROUP BY o._rid;
    """)
    n = conn.execute("SELECT count(*) FROM _cuts").fetchall()[0][0]
    if n:
        logger.info("%s: cut %d enclosing unit(s) around exclaves", src.name, n)
    conn.execute(f"""--sql
        COPY (
            SELECT u.* EXCLUDE (_rid) REPLACE (
                coalesce(ST_Difference(u.geometry, c.g), u.geometry) AS geometry
            )
            FROM _units u LEFT JOIN _cuts c USING (_rid)
        ) TO '{dest}' {PARQUET_OPTS}
    """)


def split_extended(
    conn: duckdb.DuckDBPyConnection, iso3: str, lvl: int, parts: tuple, work: Path
) -> None:
    """Write work/{part}_extended.parquet per ADM0 clip part from its units."""
    work.mkdir(parents=True, exist_ok=True)
    # Coastal units can have their interior point outside every part.
    conn.execute(
        f"""--sql
        CREATE OR REPLACE TEMP TABLE _assigned AS
        SELECT o.*, (
            SELECT arg_max(a.adm0_src, CASE WHEN ST_Within(o.geometry, a.geometry)
                THEN ST_Area(o.geometry)
                ELSE ST_Area(ST_Intersection(o.geometry, a.geometry)) END)
            FROM ({adm0_clip_sql()}) a
            WHERE a.iso3 = ? AND ST_Intersects(o.geometry, a.geometry)
        ) AS _part
        FROM read_parquet('{source_path("original", iso3)}') o
    """,
        [iso3.upper()],
    )
    lost = conn.execute(
        "SELECT count(*) FROM _assigned "
        "WHERE NOT list_contains(?, coalesce(_part, ''))",
        [list(parts)],
    )
    if n := lost.fetchall()[0][0]:
        logger.warning("%s: %d unit(s) outside its split parts", iso3, n)
    for part in parts:
        subset = work / f"{part.lower()}_subset.parquet"
        conn.execute(
            f"COPY (SELECT * EXCLUDE (_part) FROM _assigned WHERE _part = ?) "
            f"TO '{subset}' {PARQUET_OPTS}",
            [part],
        )
        extended = work / f"{part.lower()}_edge_extend.parquet"
        edge_extend(subset, extended)
        select = f"SELECT * FROM read_parquet('{extended}')"
        conform_extended(conn, select, lvl, work / f"{part.lower()}_extended.parquet")
        subset.unlink()
        extended.unlink()


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx2.TransportError):
        return True
    return isinstance(exc, httpx2.HTTPStatusError) and exc.response.is_server_error


_retry = retry(
    retry=retry_if_exception(_retryable),
    stop=stop_after_attempt(5),
    wait=wait_exponential(min=2, max=60),
    reraise=True,
)


def _client() -> httpx2.Client:
    return httpx2.Client(
        follow_redirects=True,
        timeout=httpx2.Timeout(HTTP_TIMEOUT, connect=HTTP_CONNECT_TIMEOUT),
    )


@_retry
def download(url: str, dest: Path) -> Path:
    """Stream url to dest via a .part file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with _client() as client:
        part = dest.with_name(dest.name + ".part")
        with client.stream("GET", url) as r:
            r.raise_for_status()
            with part.open("wb") as f:
                f.writelines(r.iter_bytes(chunk_size=DOWNLOAD_CHUNK_SIZE))
    part.replace(dest)
    return dest
