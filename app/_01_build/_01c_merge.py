"""Write per-iso3 and global layers, check them and move them into catalog/."""

from contextlib import closing
from itertools import product
from logging import getLogger
from pathlib import Path
from shutil import move, rmtree

import duckdb

from app.config import (
    CATALOG_DIR,
    GEOMS,
    ISO3_PARQUET_OPTS,
    MAX_LVL,
    PARQUET_OPTS,
)
from app.publish.utils import portolan
from app.utils import get_conn, global_path

from ._01a_inputs import SRC_LVL, staged_columns
from ._01b_codes import CODES_DIR
from .config import BUILD_DIR, MATCH_KEY, WLD_COLS

logger = getLogger(__name__)

ISSUES_DIR = BUILD_DIR / "issues"
ISO3_DIR = CATALOG_DIR / "iso3"
# Merged layers wait here until every level passes its checks.
STAGE_DIR = BUILD_DIR / "global"
# Code of a per-code file: the name of its CODES_DIR subfolder.
_CODE = "parse_filename(parse_dirpath(filename, 'system'), false, 'system')"
# Hilbert order over the world box, so each row group covers one area.
_ORDER = (
    "ST_Hilbert(geometry, "
    "{'min_x': -180, 'min_y': -90, 'max_x': 180, 'max_y': 90}::BOX_2D)"
)
# Area in an equal-area projection (Equal Earth), as the COD-AB schema asks.
_AREA = "ST_Area(ST_Transform(geometry, 'OGC:CRS84', 'EPSG:8857')) / 1e6"
_LEVELS = range(1, MAX_LVL + 1)
_GLOBAL = list(product(_LEVELS, GEOMS))
# A code's polygons per level, then its points and lines with every level.
_CODE_LAYERS = [f"adm{n}_polygons" for n in _LEVELS] + ["adm_points", "adm_lines"]


def merge() -> None:
    """Write and check each code's and the global layers, move them into catalog/."""
    rmtree(STAGE_DIR, ignore_errors=True)
    STAGE_DIR.mkdir(parents=True)
    codes = sorted(p for p in CODES_DIR.iterdir() if p.is_dir())
    with closing(get_conn()) as conn:
        _check_lines(conn)
        for work in codes:
            _write_code(conn, work)
        for lvl in _LEVELS:
            for geom in GEOMS:
                _copy(conn, _global_src(lvl, geom), STAGE_DIR / _name(lvl, geom))
            _check(conn, lvl)
        _merge_issues(conn)
    for lvl, geom in _GLOBAL:
        dest = global_path(lvl, geom)
        dest.parent.mkdir(parents=True, exist_ok=True)
        move(STAGE_DIR / _name(lvl, geom), dest)
    STAGE_DIR.rmdir()
    _move_codes(codes)
    rmtree(CODES_DIR)


def _write_code(conn: duckdb.DuckDBPyConnection, work: Path) -> None:
    """Write one code's layers from its package output; drop a layer with no rows."""
    code = work.name.upper()
    # level is the deepest real level a unit represents: a copied-down unit
    # keeps its source level, an ADM0 fill keeps 0.
    layers = {
        f"adm{lvl}_polygons": f"(SELECT * EXCLUDE (adm_lvl, {SRC_LVL}, geometry), "
        f"{_AREA} AS area_sqkm, least(coalesce({SRC_LVL}, 0), {lvl}) AS level, "
        f"geometry FROM '{work}/admin{lvl}.parquet')"
        for lvl in _LEVELS
    }
    units = " UNION ALL ".join(
        f"SELECT {lvl} AS lvl, adm{lvl}_pcode AS pcode, level "
        f"FROM '{work}/adm{lvl}_polygons.parquet'"
        for lvl in _LEVELS
    )
    # A point stays only at its unit's own level, an ADM0 fill once (package level
    # 1, shipped level 0); an unmatched point keeps a null level for _check.
    layers["adm_points"] = (
        "(SELECT p.* EXCLUDE (adm_lvl, geometry), g.level, p.geometry "
        f"FROM '{work}/points.parquet' p LEFT JOIN ({units}) g "
        "ON p.adm_lvl = g.lvl AND p.pcode = g.pcode "
        "WHERE g.level IS NULL OR g.level = p.adm_lvl "
        "OR (g.level = 0 AND p.adm_lvl = 1))"
    )
    # A code's lines never leave it, so both sides carry its iso3.
    layers["adm_lines"] = (
        f"(SELECT * EXCLUDE (adm_lvl, geometry), '{code}' AS a_iso3, "
        f"'{code}' AS b_iso3, adm_lvl AS level, geometry "
        f"FROM '{work}/lines.parquet')"
    )
    for name, src in layers.items():
        cols = {r[0] for r in conn.execute(f"DESCRIBE SELECT * FROM {src}").fetchall()}
        drop = ", ".join(c for c in (MATCH_KEY, "overlay_fid") if c in cols)
        exclude = f" EXCLUDE ({drop})" if drop else ""
        dest = work / f"{name}.parquet"
        _copy(conn, f"(SELECT *{exclude} FROM {src})", dest, ISO3_PARQUET_OPTS)
        rows = conn.execute(
            "SELECT num_rows FROM parquet_file_metadata(?)", [str(dest)]
        ).fetchall()[0][0]
        if not rows:
            dest.unlink()


def _global_src(lvl: int, geom: str) -> str:
    """Return every code's adm{n} polygons, or its points or lines up to level n."""
    if geom == "polygons":
        return (
            f"read_parquet('{CODES_DIR}/*/adm{lvl}_polygons.parquet', "
            "union_by_name = true)"
        )
    return (
        f"(SELECT * FROM read_parquet('{CODES_DIR}/*/adm_{geom}.parquet', "
        f"union_by_name = true) WHERE level IS NULL OR level <= {lvl})"
    )


def _copy(
    conn: duckdb.DuckDBPyConnection, src: str, dest: Path, opts: str = PARQUET_OPTS
) -> None:
    """Write src to dest in Hilbert order."""
    conn.execute(f"COPY (SELECT * FROM {src} ORDER BY {_ORDER}) TO '{dest}' {opts}")


def _name(lvl: int, geom: str) -> str:
    """Return adm{n}_{geom}.parquet."""
    return f"adm{lvl}_{geom}.parquet"


def _move_codes(codes: list[Path]) -> None:
    """Replace catalog/iso3/{code}/ layers, removing codes and layers not built."""
    built = {w.name for w in codes}
    for old in sorted(p.parent for p in ISO3_DIR.glob("*/adm1_polygons.parquet")):
        if old.name not in built:
            logger.info("iso3/%s: no longer built, removing", old.name)
            portolan("rm", "-f", f"iso3/{old.name}")
    for work in codes:
        dest = ISO3_DIR / work.name
        dest.mkdir(parents=True, exist_ok=True)
        names = [
            f"{n}.parquet" for n in _CODE_LAYERS if (work / f"{n}.parquet").exists()
        ]
        for old in sorted(dest.glob("*.parquet")):
            if old.name not in names:
                logger.info("iso3/%s/%s: not built, removing", work.name, old.name)
                for path in (old, old.with_suffix(".pmtiles")):
                    if path.exists():
                        portolan("rm", "-f", f"iso3/{work.name}/{path.name}")
        for name in names:
            move(work / name, dest / name)


def _check(conn: duckdb.DuckDBPyConnection, lvl: int) -> None:
    """Raise unless pcodes are unique, level-n units pair with points, columns kept."""
    poly, pts = STAGE_DIR / _name(lvl, "polygons"), STAGE_DIR / _name(lvl, "points")
    have = {r[0] for r in conn.execute(f"DESCRIBE FROM '{poly}'").fetchall()}
    want = {
        c
        for c, _ in staged_columns()
        if c not in (MATCH_KEY, SRC_LVL) and not (c[:3] == "adm" and int(c[3]) > lvl)
    } | {*WLD_COLS, "area_sqkm", "level"}
    if missing := want - have:
        msg = f"adm{lvl}_polygons is missing {sorted(missing)}"
        raise ValueError(msg)
    n_poly, n_codes, n_pts, n_pt_codes, n_unlabelled, n_orphan = conn.execute(f"""--sql
        SELECT (SELECT count(*) FROM '{poly}'),
               (SELECT count(DISTINCT adm{lvl}_pcode) FROM '{poly}'),
               (SELECT count(*) FROM '{pts}'),
               (SELECT count(DISTINCT pcode) FROM '{pts}'),
               (SELECT count(*) FROM (FROM '{poly}' WHERE level IN (0, {lvl})) g
                ANTI JOIN '{pts}' p ON g.adm{lvl}_pcode = p.pcode),
               (SELECT count(*) FROM '{pts}' p WHERE p.level IS NULL)
               + (SELECT count(*) FROM (FROM '{pts}' WHERE level IN (0, {lvl})) p
                  ANTI JOIN '{poly}' g ON p.pcode = g.adm{lvl}_pcode)
    """).fetchall()[0]
    if not 0 < n_poly == n_codes or n_pts != n_pt_codes or n_unlabelled or n_orphan:
        msg = (
            f"adm{lvl}: {n_poly} polygons, {n_codes} pcodes, {n_pts} points, "
            f"{n_pt_codes} point pcodes, {n_unlabelled} level-{lvl} polygons "
            f"with no point, {n_orphan} points with no polygon"
        )
        raise ValueError(msg)
    logger.info("adm%d: %d polygons, %d points", lvl, n_poly, n_pts)


def _check_lines(conn: duckdb.DuckDBPyConnection) -> None:
    """Raise if any code's lines have a null adm_lvl or one outside 1..MAX_LVL."""
    bad = conn.execute(f"""--sql
        SELECT count(*) FROM read_parquet('{CODES_DIR}/*/lines.parquet')
        WHERE adm_lvl IS NULL OR adm_lvl NOT BETWEEN 1 AND {MAX_LVL}
    """).fetchall()[0][0]
    if bad:
        msg = f"{bad} per-code lines with a null adm_lvl or one outside 1..{MAX_LVL}"
        raise ValueError(msg)


def _merge_issues(conn: duckdb.DuckDBPyConnection) -> None:
    """Merge each issues file and the validation summaries across codes, with a code."""
    rmtree(ISSUES_DIR, ignore_errors=True)
    ISSUES_DIR.mkdir(parents=True)
    names = {p.name for p in CODES_DIR.glob("*/*_issues.parquet")}
    for name in sorted(names):
        conn.execute(f"""--sql
            COPY (
                SELECT {_CODE} AS build_iso3, * EXCLUDE (filename)
                FROM read_parquet('{CODES_DIR}/*/{name}', union_by_name = true,
                                  filename = true)
            ) TO '{ISSUES_DIR / name}' {PARQUET_OPTS}
        """)
    summary = ISSUES_DIR / "validate_summary.csv"
    conn.execute(f"""--sql
        COPY (
            SELECT stage, kind, severity, sum(count)::BIGINT AS count,
                   count(DISTINCT {_CODE}) AS codes, reason
            FROM read_csv('{CODES_DIR}/*/*_validate_summary.csv', filename = true)
            GROUP BY ALL
            ORDER BY stage, severity, count DESC
        ) TO '{summary}'
    """)
    for stage, kind, count, codes in conn.execute(f"""--sql
        SELECT stage, kind, count, codes FROM '{summary}' WHERE severity = 'error'
    """).fetchall():
        logger.warning(
            "package: %d %s %s error(s) in %d code(s)", count, stage, kind, codes
        )
    logger.info("issues and validation summary: %s", ISSUES_DIR)
