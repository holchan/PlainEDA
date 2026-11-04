"""Named pad geometry uses the same editable artwork model as free artwork."""

from dataclasses import dataclass, replace
from decimal import localcontext

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.values import CanonicalPath, EntityId
from plaineda.footprint.artwork import (
    Arc,
    Artwork,
    Circle,
    Cubic,
    Geometry,
    Kind,
    Path,
    Point,
    Segment,
    semantic_data,
)


def translate(geometry: Geometry, offset: Point) -> Geometry:
    def point(value: Point) -> Point:
        with localcontext() as context:
            context.prec = 1024
            return Point(value.x + offset.x, value.y + offset.y)

    if isinstance(geometry, Circle):
        return replace(geometry, center=point(geometry.center))
    segments: list[Segment] = []
    for segment in geometry.segments:
        if isinstance(segment, Arc):
            moved = replace(
                segment,
                start=point(segment.start),
                end=point(segment.end),
                center=point(segment.center),
            )
        elif isinstance(segment, Cubic):
            moved = replace(
                segment,
                start=point(segment.start),
                end=point(segment.end),
                control1=point(segment.control1),
                control2=point(segment.control2),
            )
        else:
            moved = replace(segment, start=point(segment.start), end=point(segment.end))
        segments.append(moved)
    return Path(tuple(segments), geometry.closed)


@dataclass(frozen=True)
class PadMaster:
    name: str
    kind: str
    artwork: Artwork

    @property
    def id(self) -> EntityId:
        """Transient execution key derived from the native master name."""
        return EntityId(f"master:{self.kind.casefold()}:{self.name.casefold()}")

    @property
    def source_key(self) -> str:
        """Natural owner reference used by Footprint sources and assignments."""
        return f"padmasters[name={self.name},role={self.kind}]"

    def __post_init__(self) -> None:
        if not self.name or any(c in self.name for c in '\\/:*?"<>|'):
            raise PlainEDAError("INVALID_MASTER_NAME", "Use a local native basename.", self.name)
        CanonicalPath(self.name + ".ssm")
        if self.kind not in {"SHAPE", "FLASH"}:
            raise PlainEDAError("INVALID_MASTER_KIND", "A pad master is SHAPE or FLASH.")
        roots = [entity for entity in self.artwork.entities if entity.owner is None]
        if not roots or (self.kind == "SHAPE" and len(roots) != 1):
            raise PlainEDAError("INVALID_MASTER_GEOMETRY", "A SHAPE owns exactly one boundary.")
        for entity in self.artwork.entities:
            if (
                entity.layer != "ETCH/TOP"
                or entity.net
                or entity.kind not in {Kind.SHAPE, Kind.RECTANGLE, Kind.VOID}
                or (entity.kind is Kind.VOID and self.kind != "FLASH")
                or (entity.kind is not Kind.VOID and not entity.filled)
            ):
                raise PlainEDAError(
                    "INVALID_MASTER_GEOMETRY",
                    "Pad masters contain filled ETCH/TOP boundaries and FLASH-owned voids.",
                    entity.id.value if entity.id is not None else entity.layer,
                )

    def document(self, filename: str) -> Table:
        return table(
            freeze(
                {
                    "file": filename,
                    "role": self.kind,
                    "name": self.name,
                }
            )
        )

    @property
    def semantic_state(self) -> Table:
        return Table(
            (
                ("artwork", semantic_data(self.artwork)),
                ("kind", self.kind),
                ("name", self.name),
            )
        )
