"""Configuration constants for publishing to the portolan catalog."""

CATALOG_ID = "subnational"
CATALOG_URL = "https://source.coop/fieldmaps/subnational"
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
)
_EUROGEOGRAPHICS = (
    "This dataset includes Intellectual Property "
    "from European National Mapping and Cadastral Authorities and is licensed "
    "on behalf of these by EuroGeographics. Original dataset is available for "
    "free at https://www.mapsforeurope.org. Terms of the licence available at "
    "https://www.mapsforeurope.org/licence."
)
# SPDX ids recognized as written in cod-app's source_metadata licence column.
SPDX = {
    "CC-BY-2.5",
    "CC-BY-3.0",
    "CC-BY-3.0-IGO",
    "CC-BY-4.0",
    "CC-BY-SA-2.0",
    "CC-BY-SA-3.0",
    "CC0-1.0",
    "DL-DE-BY-2.0",
    "ODbL-1.0",
    "OGL-UK-3.0",
    "PDDL-1.0",
    "etalab-2.0",
}
# Terms page of each non-SPDX license, else the source page is linked.
LICENSE_URLS = {
    "EuroGeographics Open Data Licence 2024": "https://www.mapsforeurope.org/licence",
}
# Attribution each collection with a source under that license must carry.
LICENSE_NOTICES = {"EuroGeographics Open Data Licence 2024": _EUROGEOGRAPHICS}
