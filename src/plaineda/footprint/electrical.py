"""Authored logical net definitions and pin assignment, separate from artwork."""

from dataclasses import dataclass

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table, text
from plaineda.core.values import EntityId
from plaineda.footprint.schema import validate


@dataclass(frozen=True)
class Net:
    id: EntityId
    name: str

    def __post_init__(self) -> None:
        if not self.name or self.name != self.name.upper() or any(ord(c) < 32 for c in self.name):
            raise PlainEDAError("INVALID_NET_NAME", "A logical net requires an uppercase name.")

    def document(self) -> Table:
        return table(freeze({"id": self.id.value, "name": self.name}))


@dataclass(frozen=True)
class Relation:
    id: EntityId
    kind: str
    members: tuple[EntityId, ...]
    net: EntityId

    def __post_init__(self) -> None:
        if (
            self.kind != "NET_MEMBERS"
            or not self.members
            or len(set(self.members)) != len(self.members)
        ):
            raise PlainEDAError(
                "INVALID_ELECTRICAL_RELATION", "Use a nonempty unique pin assignment."
            )
        object.__setattr__(self, "members", tuple(sorted(self.members)))

    def document(self) -> Table:
        return table(
            freeze(
                {
                    "id": self.id.value,
                    "kind": self.kind,
                    "members": [member.value for member in self.members],
                    "net": self.net.value,
                }
            )
        )


@dataclass(frozen=True)
class Electrical:
    nets: tuple[Net, ...] = ()
    relations: tuple[Relation, ...] = ()

    def __post_init__(self) -> None:
        identities = {net.id for net in self.nets}
        if len(identities) != len(self.nets) or len({net.name for net in self.nets}) != len(
            self.nets
        ):
            raise PlainEDAError("NET_ID_CONFLICT", "Net names or identities are duplicated.")
        if any(relation.net not in identities for relation in self.relations) or len(
            {relation.net for relation in self.relations}
        ) != len(self.relations):
            raise PlainEDAError(
                "NET_REFERENCE_MISSING", "A pin relation needs one unique declared net."
            )
        claimed = [member for relation in self.relations for member in relation.members]
        relation_ids = {relation.id for relation in self.relations}
        if (
            len(set(claimed)) != len(claimed)
            or len(relation_ids) != len(self.relations)
            or relation_ids & identities
        ):
            raise PlainEDAError(
                "ELECTRICAL_RELATION_CONFLICT", "Electrical identities or members are duplicated."
            )
        object.__setattr__(self, "nets", tuple(sorted(self.nets, key=lambda net: net.name)))
        object.__setattr__(
            self, "relations", tuple(sorted(self.relations, key=lambda relation: relation.net))
        )

    def document(self) -> Table:
        return Table(
            (
                ("nets", tuple(net.document() for net in self.nets)),
                ("relations", tuple(relation.document() for relation in self.relations)),
                ("schema", "plaineda/footprint-electrical/1"),
            )
        )

    @classmethod
    def read(cls, document: Table) -> "Electrical":
        validate(document)
        nets = tuple(
            Net(EntityId(text(row.require("id"))), text(row.require("name")))
            for raw in sequence(document.require("nets"))
            if (row := table(raw))
        )
        relations = tuple(
            Relation(
                EntityId(text(row.require("id"))),
                text(row.require("kind")),
                tuple(EntityId(text(member)) for member in sequence(row.require("members"))),
                EntityId(text(row.require("net"))),
            )
            for raw in sequence(document.require("relations"))
            if (row := table(raw))
        )
        return cls(nets, relations)
