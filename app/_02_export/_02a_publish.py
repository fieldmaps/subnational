"""Register the catalog/iso3/ and catalog/global/ collections with portolan."""

from collections import Counter
from itertools import product

import app.config
from app._01_build.config import ISO3
from app.adm0 import ADM0_HUMANITARIAN, adm0_path
from app.config import CATALOG_DIR, COD_APP_URL, GEOMS, MAX_LVL
from app.publish.config import HOST, INTERNATIONAL_URL
from app.publish.utils import (
    ensure_catalog,
    finalize,
    license_fields,
    portolan,
    stale_collections,
    tile_collection,
    write_metadata,
)
from app.sources import metadata_sql, one_unit_bases
from app.utils import get_conn, global_path

from .config import GLOBAL_LICENSE, GLOBAL_LICENSE_URL

# FieldMaps produces the edge-matched layers from cod-app's source layers.
_PRODUCER = {**HOST, "roles": ["producer", *HOST["roles"]]}
_VIEW = (
    "Humanitarian world view, which groups disputed and autonomous areas with a "
    "neighbouring area, clipped to the OSM-based admin 0 polygons of "
    f"{INTERNATIONAL_URL}."
)
_ADM0 = (
    "Carries no country-level columns, coastlines or international borders: use "
    f"the admin 0 polygons, points and lines of {INTERNATIONAL_URL} for those."
)
_DESCRIPTIONS = {
    "polygons": "Admin level {n} areas, dissolved from the finest source level, "
    "with every admin column for levels 0 to {n} and source metadata.",
    "points": "One label point per admin unit of levels 1 to {n}, at the unit's "
    "own level, with its names and pcode. An area no source covers has one "
    f"point at level 0. {_ADM0}",
    "lines": "Boundary lines for admin levels 1 to {n}, each side labelled with "
    f"the units at the line's level. {_ADM0}",
}


def main() -> None:
    """Write metadata.yaml per iso3 and global collection, add, check, push."""
    ensure_catalog(license_fields(GLOBAL_LICENSE, GLOBAL_LICENSE_URL))
    adm1 = global_path(1, "polygons")
    if not adm1.exists():
        msg = f"{adm1} is missing: run the build step first"
        raise FileNotFoundError(msg)
    conn = get_conn()
    stamp = conn.execute(f"SELECT max(wld_date) FROM '{adm1}'").fetchall()[0][0]
    conn.close()
    notes = _source_notes()
    write_metadata(
        CATALOG_DIR / "global",
        title="Global edge-matched layers",
        description=_VIEW,
        **license_fields(GLOBAL_LICENSE, GLOBAL_LICENSE_URL),
        providers=[_PRODUCER],
        processing_notes=notes,
    )
    when = ["--datetime", str(stamp)[:10]] if stamp else []
    _publish_codes(when, notes)
    force = ["--force"] if app.config.FORCE_PMTILES else []
    for lvl, geom in product(range(1, MAX_LVL + 1), GEOMS):
        folder = f"global/adm{lvl}-{geom}"
        write_metadata(
            CATALOG_DIR / folder,
            title=f"ADM{lvl} {geom} (humanitarian view, ODbL)",
            description=f"{_DESCRIPTIONS[geom].format(n=lvl)} {_VIEW}",
            **license_fields(GLOBAL_LICENSE, GLOBAL_LICENSE_URL),
            providers=[_PRODUCER],
            processing_notes=notes,
        )
        tile_collection(CATALOG_DIR / folder, force=app.config.FORCE_PMTILES)
        portolan("add", folder, *when, *force)
    finalize(changed=True)


def _publish_codes(when: list[str], notes: str) -> None:
    """Write metadata per iso3 collection; tile and add the changed ones."""
    write_metadata(
        CATALOG_DIR / "iso3",
        title="Edge-matched layers by ISO3",
        description=f"The global layers cut by world-view iso3, one collection each. "
        f"{_VIEW}",
        **license_fields(GLOBAL_LICENSE, GLOBAL_LICENSE_URL),
    )
    conn = get_conn()
    names = dict(
        conn.execute(
            f"SELECT lower({ISO3}), any_value(adm0_name1) "
            f"FROM read_parquet('{adm0_path(ADM0_HUMANITARIAN)}') GROUP BY 1"
        ).fetchall()
    )
    notices = dict(
        conn.execute(
            f"SELECT DISTINCT source, notice FROM ({metadata_sql()}) "
            "WHERE notice IS NOT NULL"
        ).fetchall()
    )
    stale = stale_collections()
    for folder in sorted(
        p.parent for p in (CATALOG_DIR / "iso3").glob("*/adm1_polygons.parquet")
    ):
        code = folder.name
        srcs = conn.execute(
            f"SELECT DISTINCT source, producer, licence, url "
            f"FROM '{folder}/adm1_polygons.parquet' WHERE source IS NOT NULL "
            "ORDER BY ALL"
        ).fetchall()
        changed = write_metadata(
            folder,
            title=f"{names[code]} ({code.upper()}) edge-matched layers",
            description=_code_description(srcs, notices),
            **license_fields(GLOBAL_LICENSE, GLOBAL_LICENSE_URL),
            providers=[_PRODUCER],
            processing_notes=notes,
            keywords=[code.upper()],
        )
        if (
            app.config.FORCE_PMTILES
            or changed
            or f"iso3/{code}" in stale
            or not (folder / "versions.json").exists()
        ):
            tile_collection(folder, force=app.config.FORCE_PMTILES)
            portolan("add", f"iso3/{code}", *when, "--force")
    conn.close()


def _code_description(srcs: list[tuple], notices: dict[str, str]) -> str:
    """Describe one iso3 collection's layers, sources and required notices."""
    used = "; ".join(
        f"{name} ({', '.join(filter(None, (lic, url)))})" for _, name, lic, url in srcs
    )
    text = (
        f"Polygons for each admin level 1 to {MAX_LVL}. Points and lines hold "
        "every level, each unit and boundary once at its own level. "
        + (f"Sources: {used}. " if srcs else "")
        + "Parts no source covers repeat their admin 0 area at every level. "
    )
    used_notices = sorted({notices[src] for src, *_ in srcs if src in notices})
    return f"{text}{_ADM0} {_VIEW}" + "".join(f" {n}" for n in used_notices)


def _source_notes() -> str:
    """Summarize source and SPDX license counts across the build's source inputs."""
    conn = get_conn()
    rows = conn.execute(
        f"SELECT source, licence, licence_url FROM ({metadata_sql()}) "
        "WHERE NOT list_contains(?, key)",
        [sorted(one_unit_bases(conn))],
    ).fetchall()
    conn.close()
    srcs = Counter(src for src, _, _ in rows)
    lics = Counter(license_fields(lic, lurl)["license"] for _, lic, lurl in rows)
    src_text = ", ".join(f"{n} from {s}" for s, n in srcs.most_common())
    lic_text = "; ".join(f"{lic} ({n})" for lic, n in lics.most_common())
    return (
        f"Built from the source layers of {COD_APP_URL}/source ({src_text}), "
        f"edge-matched with topo-tools. Source licenses: {lic_text}."
    )
