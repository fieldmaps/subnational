"""Shared paths and constants used across pipeline stages."""

import os
from pathlib import Path

from dotenv import load_dotenv

# 32 MB row groups before compression (~15 MB on disk) for remote area queries.
PARQUET_OPTS = (
    "(COMPRESSION ZSTD, COMPRESSION_LEVEL 15, GEOPARQUET_VERSION V2, "
    "ROW_GROUP_SIZE_BYTES '32MB')"
)
# One country holds few 32 MB groups, each spanning most of it; 8 MB keeps locality.
ISO3_PARQUET_OPTS = PARQUET_OPTS.replace("'32MB'", "'8MB'")
os.environ["OGR_ORGANIZE_POLYGONS"] = "ONLY_CCW"

load_dotenv(Path(__file__).parent.parent / ".env")

_BOOL_VALS = ("YES", "ON", "TRUE", "1")
DEBUG: bool = os.getenv("DEBUG", "").upper() in _BOOL_VALS
PUSH: bool = os.getenv("PUSH", "").upper() in _BOOL_VALS
FORCE_PMTILES: bool = os.getenv("FORCE_PMTILES", "").upper() in _BOOL_VALS

PKG_DIR = Path(__file__).parent
TMP_DIR = PKG_DIR.parent / "tmp"

CATALOG_DIR = PKG_DIR.parent / "catalog"

# cod-app catalog holding source/{iso3}/; COD_APP_URL when it has no source/ layers.
COD_APP_CATALOG = Path(
    os.getenv(
        "COD_APP_CATALOG", PKG_DIR.parents[2] / "OCHA-DAP" / "cod-app" / "catalog"
    )
)
COD_APP_URL = "https://data.source.coop/hdx/cod-site"
# iso3s split into one input layer per ADM0 clip part.
PARTS = {
    "geo": ("GEO_1", "GEO_2", "GEO_3"),
    "jam": ("JAM_1",),
    "srb": ("SRB_1", "SRB_2", "SRB_3"),
    "zaf": ("ZAF_1",),
}
MAX_LVL = 4

GEOMS = ("polygons", "lines", "points")
HTTP_TIMEOUT = 60
HTTP_CONNECT_TIMEOUT = 30
DOWNLOAD_CHUNK_SIZE = 4 * 1024 * 1024
