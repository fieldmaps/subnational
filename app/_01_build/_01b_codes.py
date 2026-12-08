"""Edge-mosaic, fill down and package each world-view iso3 code, in parallel."""

import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing
from logging import WARNING, Handler, LogRecord, getLogger
from pathlib import Path
from shutil import rmtree

from topo_tools.api import edge_mosaic, package, package_lines, schema_fill

from app.config import PARQUET_OPTS, PARTS
from app.sources import one_unit_bases, source_dir
from app.utils import get_conn

from ._01a_inputs import PARENT, SRC_LVL, input_path, stage, staged_columns
from .config import (
    ADM0_FILL,
    BUILD_DIR,
    CODE_FIELD,
    ISO3,
    MATCH_KEY,
    NAME_FIELD,
    THREADS,
    WLD_COLS,
    WORKERS,
)

logger = getLogger(__name__)

CODES_DIR = BUILD_DIR / "iso3"


class _Unpaired(Handler):
    """Record topo-tools' warning that an input ran without its originals."""

    def __init__(self) -> None:
        super().__init__(WARNING)
        self.hit = False

    def emit(self, record: LogRecord) -> None:
        self.hit |= "runs without originals" in record.getMessage()


def build_codes(sources: dict[str, dict]) -> None:
    """Package every iso3 code into CODES_DIR/{code}/, largest inputs first."""
    rmtree(CODES_DIR, ignore_errors=True)
    CODES_DIR.mkdir(parents=True)
    with closing(get_conn()) as conn:
        rows = conn.execute(
            f"SELECT {ISO3}, list(DISTINCT lower({MATCH_KEY})) FROM '{PARENT}' "
            "GROUP BY ALL"
        ).fetchall()
        # A one-unit source adds no subdivision; its code is filled from ADM0.
        one_unit = one_unit_bases(conn)
    if unmatched := set(sources) - {k for _, keys in rows for k in keys}:
        msg = f"source keys with no parent row: {sorted(unmatched)}"
        raise ValueError(msg)
    codes = {
        code: {
            k: sources[k]
            for k in sorted(keys)
            if k in sources and k.split("_", maxsplit=1)[0] not in one_unit
        }
        for code, keys in rows
    }
    size = {
        code: sum(input_path(k).stat().st_size for k in inputs)
        for code, inputs in codes.items()
    }
    pool = ProcessPoolExecutor(WORKERS)
    try:
        jobs = {
            pool.submit(_code_job, code, codes[code]): code
            for code in sorted(codes, key=lambda c: -size[c])
        }
        for done, job in enumerate(as_completed(jobs), 1):
            logger.info(
                "%s done in %.0fs (%d/%d)", jobs[job], job.result(), done, len(jobs)
            )
    finally:
        pool.shutdown(cancel_futures=True)


def _code_job(code: str, inputs: dict[str, dict]) -> float:
    """Write CODES_DIR/{code}/admin{n}, points and lines from the code's parent rows."""
    t0 = time.perf_counter()
    work = CODES_DIR / code.lower()
    work.mkdir()
    parent, filled = work / "parent.parquet", work / "filled.parquet"
    with closing(get_conn(threads=THREADS)) as conn:
        conn.execute(
            f"COPY (SELECT * FROM '{PARENT}' WHERE {ISO3} = ?) "
            f"TO '{parent}' {PARQUET_OPTS}",
            [code],
        )
        staged = [work / f"{key}_staged.parquet" for key in inputs]
        for (key, meta), dest in zip(inputs.items(), staged, strict=True):
            stage(conn, key, meta, dest)
        if not inputs:
            _fill_rows(conn, parent, work / "rows.parquet")
    if inputs:
        _mosaic(code, work, staged, parent, filled)
        _add_back(code, work, inputs, filled)
    else:
        rows = work / "rows.parquet"
        schema_fill(rows, filled, name_field=NAME_FIELD, code_field=CODE_FIELD)
        rows.unlink()
    _package(code, work, filled)
    for path in (parent, filled, *staged):
        path.unlink()
    return time.perf_counter() - t0


def _mosaic(
    code: str, work: Path, staged: list[Path], parent: Path, filled: Path
) -> None:
    """Edge-mosaic the staged inputs to their parent rows, filling uncovered parts."""
    keys = [p.name.removesuffix("_staged.parquet") for p in staged]
    bases = {k.split("_", maxsplit=1)[0] for k in keys}
    originals = sorted(source_dir() / b / f"{b}_original.parquet" for b in bases)
    unpaired = _Unpaired()
    mosaic_log = getLogger("topo_tools.api.edge_mosaic")
    mosaic_log.addHandler(unpaired)
    try:
        edge_mosaic(
            input_paths=staged,
            overlay_path=parent,
            output_path=filled,
            issues_path=work / "mosaic_issues.parquet",
            original_paths=originals,
            match_column=MATCH_KEY,
            merge=True,
            overlay_include=list(WLD_COLS),
            input_exclude=[MATCH_KEY],
            fill=ADM0_FILL,
            clean=False,
            fill_schema=True,
            name_field=NAME_FIELD,
            code_field=CODE_FIELD,
            threads=THREADS,
            tmp_dir=work,
        )
    finally:
        mosaic_log.removeHandler(unpaired)
    if originals and unpaired.hit:
        msg = f"{code}: an input pairs with no original by adm{{n}}_pcode"
        raise RuntimeError(msg)


def _add_back(code: str, work: Path, inputs: dict[str, dict], filled: Path) -> None:
    """Append to filled each original unit edge_mosaic dropped that no ADM0 row touches.

    A unit of a multi-part base goes to its nearest part, which may be another code's.
    """
    bases: dict[str, list[str]] = {}
    for key in inputs:
        bases.setdefault(key.split("_", maxsplit=1)[0], []).append(key)
    rows, added = work / "added_rows.parquet", work / "added.parquet"
    found = []
    with closing(get_conn(threads=THREADS)) as conn:
        for base, keys in bases.items():
            key, d = keys[0], inputs[keys[0]][SRC_LVL]
            staged = work / f"{base}_original_staged.parquet"
            stage(conn, key, inputs[key], staged, tier="original")
            conn.execute(f"""--sql
                CREATE OR REPLACE TEMP TABLE cand AS
                SELECT * EXCLUDE ({MATCH_KEY}), ST_XMin(geometry) AS x0,
                    ST_XMax(geometry) AS x1, ST_YMin(geometry) AS y0,
                    ST_YMax(geometry) AS y1
                FROM '{staged}'
                WHERE adm{d}_pcode IS NOT NULL AND adm{d}_pcode NOT IN (
                    SELECT adm{d}_pcode FROM '{filled}' WHERE adm{d}_pcode IS NOT NULL)
            """)
            staged.unlink()
            if not conn.execute("SELECT count(*) FROM cand").fetchall()[0][0]:
                continue
            parts = [p.upper() for p in PARTS.get(base, (key,))]
            # One part is the nearest by default; distance only splits real parts.
            near = (
                f"(SELECT DISTINCT adm{d}_pcode AS pc, '{parts[0]}' AS {MATCH_KEY} "
                "FROM out)"
                if len(parts) == 1
                else f"""(SELECT o.adm{d}_pcode AS pc, arg_min(p.{MATCH_KEY},
                        ST_Distance(p.geom, o.geometry)) AS {MATCH_KEY}
                    FROM out o JOIN par p ON list_contains($parts, p.{MATCH_KEY})
                    GROUP BY 1)"""
            )
            table = f"back_{len(found)}"
            conn.execute(
                f"""--sql
                CREATE OR REPLACE TEMP TABLE par AS
                SELECT {MATCH_KEY}, {ISO3}, {", ".join(WLD_COLS)}, geom,
                    ST_XMin(geom) AS x0, ST_XMax(geom) AS x1,
                    ST_YMin(geom) AS y0, ST_YMax(geom) AS y1
                FROM '{PARENT}';
                CREATE OR REPLACE TEMP TABLE out AS
                SELECT * EXCLUDE (x0, x1, y0, y1) FROM cand c WHERE NOT EXISTS (
                    SELECT 1 FROM par p
                    WHERE p.x0 <= c.x1 AND p.x1 >= c.x0
                      AND p.y0 <= c.y1 AND p.y1 >= c.y0
                      AND ST_Intersects(p.geom, c.geometry));
                CREATE TEMP TABLE {table} AS
                SELECT o.*, n.{MATCH_KEY}, {", ".join(f"p.{c}" for c in WLD_COLS)}
                FROM out o
                JOIN {near} n ON n.pc = o.adm{d}_pcode
                JOIN par p ON p.{MATCH_KEY} = n.{MATCH_KEY}
                WHERE p.{ISO3} = $code
            """,
                {"code": code, **({"parts": parts} if len(parts) > 1 else {})},
            )
            found.append(table)
        if not found:
            return
        union = " UNION ALL BY NAME ".join(f"SELECT * FROM {t}" for t in found)
        n = conn.execute(f"SELECT count(*) FROM ({union})").fetchall()[0][0]
        if not n:
            return
        conn.execute(f"COPY ({union}) TO '{rows}' {PARQUET_OPTS}")
    logger.info("%s: %d unit(s) added back outside the ADM0", code, n)
    schema_fill(
        rows,
        added,
        name_field=NAME_FIELD,
        code_field=CODE_FIELD,
        threads=THREADS,
        tmp_dir=work,
    )
    merged = work / "filled_added.parquet"
    with closing(get_conn(threads=THREADS)) as conn:
        cols = conn.execute(f"DESCRIBE FROM '{filled}'").fetchall()
        have = {r[0] for r in conn.execute(f"DESCRIBE FROM '{added}'").fetchall()}
        pick = ", ".join(
            f'"{c}"' if c in have else f'NULL::{t} AS "{c}"' for c, t, *_ in cols
        )
        conn.execute(
            f"COPY (SELECT * FROM '{filled}' UNION ALL SELECT {pick} FROM '{added}') "
            f"TO '{merged}' {PARQUET_OPTS}"
        )
    rows.unlink()
    added.unlink()
    merged.replace(filled)


def _fill_rows(conn: object, parent: Path, rows: Path) -> None:
    """Write parent's ADM0 parts as staged rows, for a code with no input."""
    cols = [
        f"{ADM0_FILL[c]}::{t} AS {c}"
        if c in ADM0_FILL
        else f"geom AS {c}"
        if c == "geometry"
        else f"NULL::{t} AS {c}"
        for c, t in staged_columns()
        if c != MATCH_KEY
    ]
    conn.execute(  # type: ignore[attr-defined]
        f"""--sql
        COPY (SELECT {MATCH_KEY}, {", ".join(cols)}, {", ".join(WLD_COLS)}
              FROM '{parent}')
        TO '{rows}' {PARQUET_OPTS}
    """
    )


def _package(code: str, work: Path, filled: Path) -> None:
    """Package filled into work/admin{n}, points and lines for levels 1 and up."""
    # Clip seams are accepted; validation errors are reported, not raised.
    package(
        filled,
        work / "{x}.parquet",
        name_field=NAME_FIELD,
        code_field=CODE_FIELD,
        min_level=1,
        clean=False,
        block=False,
        threads=THREADS,
        tmp_dir=work,
        # A coarser unit is as real as its shallowest row; sum would overcount.
        aggregations={SRC_LVL: "min"},
    )
    lines_input = work / "lines_input.parquet"
    with closing(get_conn(threads=THREADS)) as conn:
        parts = conn.execute(
            f"SELECT count(DISTINCT adm0_pcode) FROM '{filled}'"
        ).fetchall()[0][0]
        if parts <= 1:
            return
        # Edges between parts bound adm1 units of the code, not ADM0 ones.
        conn.execute(
            f"COPY (SELECT * REPLACE (? AS adm0_pcode) FROM '{filled}') "
            f"TO '{lines_input}' {PARQUET_OPTS}",
            [code],
        )
    package_lines(
        lines_input,
        work / "lines.parquet",
        NAME_FIELD,
        CODE_FIELD,
        min_level=1,
        threads=THREADS,
        tmp_dir=work,
        check_topology=False,
    )
    lines_input.unlink()
