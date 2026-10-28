"""Explicit pre-bundle source fixture for the legacy native persistence suite."""

from plaineda.core.document import Table, dumps, load
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Artwork
from plaineda.footprint.operations import create as create_blank
from plaineda.footprint.package import blank, read


def create(destination, name, state, **options):
    """Keep old-layout fixture declarations explicit; product blanks have no artwork."""
    package = create_blank(destination, name, state, **options)
    (destination / "design.toml").write_text(dumps(package.section("design")), encoding="utf8")
    artwork_io.write(destination / "artwork.toml", Artwork("artwork", package.units, ()))
    document = (
        blank("artwork")
        .without("source")
        .with_field("documents", (Table((("file", "artwork.toml"), ("id", "artwork"))),))
    )
    manifest = load(destination / "footprint.toml")
    domains = (
        manifest.require("domains")
        .with_field("design", "design.toml")
        .with_field("artwork", Table((("inline", document),)))
    )
    (destination / "footprint.toml").write_text(
        dumps(manifest.with_field("domains", domains)), encoding="utf8"
    )
    return read(destination)
