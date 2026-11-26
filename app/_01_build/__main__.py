"""Build catalog/iso3/ and catalog/global/ from cod-app's picked source layers."""

from app.publish.utils import sync_catalog
from app.sources import pull_sources

from . import _01a_inputs, _01b_codes, _01c_merge


def main() -> None:
    """Pull both catalogs, write the ADM0 parent, package every iso3 code, merge."""
    sync_catalog()
    pull_sources()
    sources = _01a_inputs.sources()
    _01a_inputs.split_parts(sources)
    _01a_inputs.write_parent(list(sources))
    _01b_codes.build_codes(sources)
    _01c_merge.merge()


if __name__ == "__main__":
    main()
