"""Derive artwork editing choices from canonical owners; views own no design state."""

from dataclasses import dataclass
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table, text
from plaineda.core.resolution import EMPTY_RESOLVER, Resolver
from plaineda.footprint.artwork import Artwork, Kind
from plaineda.footprint.package import read
from plaineda.footprint.technology import Technology

DEFAULT_LAYERS = (
    "PACKAGE GEOMETRY/SILKSCREEN_TOP",
    "PACKAGE GEOMETRY/ASSEMBLY_TOP",
    "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
)


@dataclass(frozen=True)
class Context:
    document: str
    label: str
    role: str
    name: str
    layers: tuple[str, ...]
    nets: tuple[str, ...]
    kinds: tuple[Kind, ...]
    artifact: str = ""

    def data(self) -> Table:
        fields: dict[str, object] = {
            "schema": "plaineda/artwork-context/1",
            "document": self.document,
            "label": self.label,
            "role": self.role,
            "name": self.name,
            "layers": list(self.layers),
            "nets": list(self.nets),
            "kinds": [kind.value for kind in self.kinds],
        }
        if self.artifact:
            fields["artifact"] = self.artifact
        return table(freeze(fields))


def context(
    file: Path, artwork: Artwork, resolver: Resolver = EMPTY_RESOLVER, *, owner: Path | None = None
) -> Context:
    """An explicit owner supplies editing choices; directory ancestors are not authority."""
    location = file.resolve()
    layers = {entity.layer for entity in artwork.entities}
    nets = {entity.net for entity in artwork.entities if entity.net}
    label, role, name, artifact = file.stem, "ARTWORK", "", ""
    if owner is not None:
        package = read(owner, resolver)
        section = next(section for section in package.sections if section.name == "artwork")
        owners = dict(section.resources)
        selected = next((art for path, art in package.artworks if path.resolve() == location), None)
        if selected is not None:
            artwork = selected
        master = next(
            (
                item
                for item in package.masters
                if owners.get(item.source_key, Path()).resolve() == location
            ),
            None,
        )
        if master is not None:
            artwork = master.artwork
            artifact = package.id.value
            return Context(
                    master.source_key,
                    master.name,
                    master.kind,
                    master.name,
                    ("ETCH/TOP",),
                    (),
                    (Kind.SHAPE, Kind.RECTANGLE, Kind.VOID)
                    if master.kind == "FLASH"
                    else (Kind.SHAPE, Kind.RECTANGLE),
                    artifact,
                )
        elif artwork.id in owners and owners[artwork.id].resolve() == location:
            artifact = package.id.value
            technology = Technology.read(package.section("technology"))
            layers.update(layer.name for layer in technology.layers)
            conductors = tuple(
                layer.name for layer in technology.stackup if layer.kind in {"CONDUCTOR", "PLANE"}
            )
            layers.update("ETCH/" + layer for layer in conductors or ("TOP", "BOTTOM"))
            nets.update(
                text(table(row).require("name"))
                for row in sequence(package.section("electrical").require("nets"))
            )
    layers.update(DEFAULT_LAYERS)
    if not artifact:
        layers.update(("ETCH/TOP", "ETCH/BOTTOM"))
    return Context(
        artwork.id,
        label,
        role,
        name,
        tuple(sorted(layers)),
        tuple(sorted(nets)),
        tuple(Kind),
        artifact,
    )


def validate_role(artwork: Artwork, role: str, name: str) -> None:
    """Use the shared master model for both GUI and automation edits."""
    if role == "ARTWORK":
        if name:
            raise PlainEDAError("INVALID_ARTWORK_ROLE", "Only a pad master has a native name.")
        return
    from plaineda.footprint.masters import PadMaster

    PadMaster(name, role, artwork)
