"""Write the per-key ADM0 parent rows and stage each cod-app input layer."""

import re
from contextlib import closing
from pathlib import Path

import duckdb

from app.adm0 import ADM0_HUMANITARIAN, adm0_clip_sql, adm0_path
from app.config import MAX_LVL, PARQUET_OPTS, PARTS
from app.sources import (
    CLAMP,
    LATIN,
    PROVENANCE,
    columns,
    depth,
    metadata_sql,
    source_path,
    split_extended,
)
from app.utils import get_conn

from .config import ADM0_FILL, BUILD_DIR, MATCH_KEY, WLD_COLS

PARENT = BUILD_DIR / "parent.parquet"
# Per-part extended layers of multi-part PARTS keys.
SPLIT_DIR = BUILD_DIR / "inputs"
# Each unit's source depth; the merge turns it into level, then drops it.
SRC_LVL = "src_lvl"


def sources() -> dict[str, dict]:
    """Return each input key's src_lvl, valid_from and PROVENANCE, one per part."""
    with closing(get_conn()) as conn:
        cur = conn.execute(metadata_sql())
        names = [d[0] for d in cur.description]
        rows = [dict(zip(names, r, strict=True)) for r in cur.fetchall()]
        for row in rows:
            row[SRC_LVL] = depth(conn, source_path("original", row["key"]))
    out = {}
    for row in rows:
        key = row.pop("key")
        for part in PARTS.get(key, (key,)):
            out[part.lower()] = row
    return out


def split_parts(sources: dict[str, dict]) -> None:
    """Write SPLIT_DIR/{part}_extended.parquet for each multi-part PARTS iso3."""
    with closing(get_conn()) as conn:
        for iso3, parts in PARTS.items():
            if len(parts) > 1 and (meta := sources.get(parts[0].lower())):
                split_extended(conn, iso3, meta[SRC_LVL], parts, SPLIT_DIR)


def input_path(key: str) -> Path:
    """Return key's extended layer: its split part, else cod-app's own."""
    base = key.split("_", maxsplit=1)[0]
    if len(PARTS.get(base, ())) > 1:
        return SPLIT_DIR / f"{key}_extended.parquet"
    return source_path("extended", base)


def staged_columns() -> list[tuple[str, str]]:
    """Return every staged (column, type): levels, tail, source depth, provenance."""
    return [
        (MATCH_KEY, "VARCHAR"),
        *columns(MAX_LVL),
        (SRC_LVL, "INTEGER"),
        *((c, "VARCHAR") for c in PROVENANCE),
    ]


def write_parent(keys: list[str]) -> None:
    """Write PARENT: the clip ADM0 merged per match key, with world-view columns.

    A part keeps its own key when an input has it, else merges under its iso3.
    Fill columns come from the part's own row: unmatched keys are single parts.
    """
    wld = ", ".join(f"w.{c}" for c in WLD_COLS)
    part = [c for c in ADM0_FILL.values() if c not in (*WLD_COLS, "version")]
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    with closing(get_conn()) as conn:
        conn.execute(
            f"""--sql
            COPY (
                WITH clip AS ({adm0_clip_sql()}), wld AS (
                    SELECT * EXCLUDE (geometry)
                    FROM read_parquet('{adm0_path(ADM0_HUMANITARIAN)}')
                    QUALIFY row_number() OVER (PARTITION BY iso3 ORDER BY adm0_id) = 1
                ), keyed AS (
                    SELECT CASE WHEN list_contains($keys, adm0_src) THEN adm0_src
                                WHEN list_contains($keys, iso3) THEN iso3
                                ELSE adm0_src END AS {MATCH_KEY},
                           iso3, adm0_id, {", ".join(part)}, geometry
                    FROM clip
                ), merged AS (
                    SELECT {MATCH_KEY}, arg_min(iso3, adm0_id) AS iso3,
                           {", ".join(f"arg_min({c}, adm0_id) AS {c}" for c in part)},
                           ST_Union_Agg(geometry)::GEOMETRY AS geom
                    FROM keyed
                    GROUP BY {MATCH_KEY}
                )
                SELECT k.{MATCH_KEY}, {wld}, {", ".join(f"k.{c}" for c in part)},
                       1::INTEGER AS version, k.geom
                FROM merged k
                LEFT JOIN wld w ON k.iso3 = w.iso3
                ORDER BY k.{MATCH_KEY}
            ) TO '{PARENT}' {PARQUET_OPTS}
        """,
            {"keys": [k.upper() for k in keys]},
        )


def stage(
    conn: duckdb.DuckDBPyConnection,
    key: str,
    meta: dict,
    dest: Path,
    tier: str = "extended",
) -> None:
    """Write key's layer with every level's columns, its depth and provenance.

    Levels past the source's depth stay null so schema_fill copies the deepest down.
    """
    base = key.split("_", maxsplit=1)[0]
    path = input_path(key) if tier == "extended" else source_path(tier, base)
    have = {r[0] for r in conn.execute(f"DESCRIBE FROM '{path}'").fetchall()}
    d = meta[SRC_LVL]
    # A row repeating a parent's pcode is that parent copied down: its level.
    when = " ".join(
        "WHEN "
        + " AND ".join(f"adm{j}_pcode = adm{d}_pcode" for j in range(k, d))
        + f" THEN {k}"
        for k in range(1, d)
    )
    fixed = {
        "version": "1",
        "updated": "NULL::DATE",
        "valid_to": "NULL::DATE",
        SRC_LVL: f"(CASE {when} ELSE {d} END)" if when else str(d),
    }
    params = {c: meta[c] for c in ("valid_from", *PROVENANCE)}
    cols = [
        f"${MATCH_KEY}::VARCHAR AS {MATCH_KEY}",
        *(
            f"{CLAMP} AS geometry"
            if c == "geometry"
            else f"{fixed[c]}::{t} AS {c}"
            if c in fixed
            else f"${c}::{t} AS {c}"
            if c in params
            else _col(c, t, have)
            if c in have
            else f'NULL::{t} AS "{c}"'
            for c, t in staged_columns()
            if c != MATCH_KEY
        ),
    ]
    conn.execute(
        f"COPY (SELECT {', '.join(cols)} FROM read_parquet('{path}')) "
        f"TO '{dest}' {PARQUET_OPTS}",
        {MATCH_KEY: key.upper(), **params},
    )


def _col(col: str, typ: str, have: set[str]) -> str:
    """Cast `col`; a null adm{n}_name takes the first Latin-script name1..3."""
    value = f'"{col}"'
    if re.fullmatch(r"adm\d_name", col):
        alts = [f"{col}{i}" for i in (1, 2, 3) if f"{col}{i}" in have]
        latin = (
            f"""CASE WHEN regexp_full_match("{a}", '{LATIN}') THEN "{a}" END"""
            for a in alts
        )
        value = f"coalesce({', '.join((value, *latin))})"
    return f'CAST({value} AS {typ}) AS "{col}"'
