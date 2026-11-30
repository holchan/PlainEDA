"""Authored logical net definitions and their binding to Footprint pins."""

from __future__ import annotations

from dataclasses import InitVar, dataclass, field
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table, text
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import (
    Padstack,
    Pin,
    Via,
    contact_reference_matches,
    pin_source_reference,
)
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
    validate_members: InitVar[bool] = True
    authored_members: tuple[EntityId, ...] = field(init=False, compare=False, repr=False)

    def __post_init__(self, validate_members: bool) -> None:
        members = tuple(self.members)
        if (
            self.kind != "NET_MEMBERS"
            or not members
            or validate_members and len(set(members)) != len(members)
        ):
            raise PlainEDAError(
                "INVALID_ELECTRICAL_RELATION", "Use a nonempty unique pin assignment."
            )
        object.__setattr__(self, "authored_members", members)
        object.__setattr__(self, "members", tuple(sorted(members)))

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
class PinNetBinding:
    """One authored member resolved to its unique Pin and declared Net."""

    relation: EntityId
    relation_index: int
    member_index: int
    selector: EntityId
    pin: Pin
    net: Net
    source_reference: str


@dataclass(frozen=True)
class ElectricalBinding:
    """Resolved assignments in authored relation and member order."""

    members: tuple[PinNetBinding, ...] = ()

    def source_document(self, electrical: Electrical) -> Table:
        """Write each bound pin by its stable source selector."""
        by_relation: dict[EntityId, list[PinNetBinding]] = {}
        for member in self.members:
            by_relation.setdefault(member.relation, []).append(member)
        relations = tuple(
            Relation(
                relation.id,
                relation.kind,
                tuple(
                    EntityId(member.source_reference)
                    for member in sorted(
                        by_relation.get(relation.id, ()), key=lambda item: item.member_index
                    )
                ),
                relation.net,
            )
            for relation in electrical.authored_relations
        )
        return Electrical(electrical.nets, relations).document()


@dataclass(frozen=True)
class Electrical:
    nets: tuple[Net, ...] = ()
    relations: tuple[Relation, ...] = ()
    validate_claims: InitVar[bool] = True
    authored_relations: tuple[Relation, ...] = field(init=False, compare=False, repr=False)

    def __post_init__(self, validate_claims: bool) -> None:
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
        claimed = [member for relation in self.relations for member in relation.authored_members]
        relation_ids = {relation.id for relation in self.relations}
        if (
            len(relation_ids) != len(self.relations)
            or relation_ids & identities
            or validate_claims and len(set(claimed)) != len(claimed)
        ):
            raise PlainEDAError(
                "ELECTRICAL_RELATION_CONFLICT", "Electrical identities or members are duplicated."
            )
        object.__setattr__(self, "authored_relations", tuple(self.relations))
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

    def bind(
        self,
        pins: tuple[Pin, ...],
        vias: tuple[Via, ...],
        recipes: tuple[Padstack, ...] = (),
        *,
        source: Path | None = None,
    ) -> ElectricalBinding:
        """Resolve selectors to pins and reject duplicate physical membership."""
        pins_by_id = {pin.id: pin for pin in pins}
        nets_by_id = {net.id: net for net in self.nets}
        claimed: dict[EntityId, PinNetBinding] = {}
        bound: list[PinNetBinding] = []

        for relation_index, relation in enumerate(self.authored_relations):
            within_relation: set[EntityId] = set()
            net = nets_by_id[relation.net]
            for member_index, selector in enumerate(relation.authored_members):
                location = _member_location(
                    source, relation_index, relation, member_index, selector.value
                )
                matches = contact_reference_matches(selector.value, pins, vias, recipes)
                if len(matches) > 1:
                    raise PlainEDAError(
                        "AMBIGUOUS_CONTACT_OWNER_REFERENCE",
                        "An electrical member resolves to more than one native owner.",
                        location,
                    )
                if len(matches) != 1 or matches[0] not in pins_by_id:
                    raise PlainEDAError(
                        "RELATION_TARGET_NOT_FOUND",
                        f"Net '{net.name}' selects missing Pin '{selector.value}'.",
                        location,
                    )

                pin_id = matches[0]
                pin = pins_by_id[pin_id]
                resolved_location = _member_location(
                    source,
                    relation_index,
                    relation,
                    member_index,
                    selector.value,
                    pin_id.value,
                )
                if pin_id in within_relation:
                    raise PlainEDAError(
                        "INVALID_ELECTRICAL_RELATION",
                        f"Relation '{relation.id.value}' selects Pin '{pin_id.value}' more than "
                        "once. Remove or change this member.",
                        resolved_location,
                        "Remove this member or change it to a different Pin.",
                    )
                previous = claimed.get(pin_id)
                if previous is not None:
                    raise PlainEDAError(
                        "ELECTRICAL_RELATION_CONFLICT",
                        f"Pin '{pin_id.value}' is assigned to both net '{previous.net.name}' "
                        f"and net '{net.name}'. Remove or change this assignment so the Pin "
                        "belongs to only one net.",
                        resolved_location,
                        f"Remove Pin '{selector.value}' from one of these nets, or change its "
                        "selector to a different Pin.",
                    )

                within_relation.add(pin_id)
                item = PinNetBinding(
                    relation.id,
                    relation_index,
                    member_index,
                    selector,
                    pin,
                    net,
                    pin_source_reference(pin, recipes),
                )
                claimed[pin_id] = item
                bound.append(item)
        return ElectricalBinding(tuple(bound))

    @classmethod
    def read(cls, document: Table, *, validate_claims: bool = True) -> Electrical:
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
                validate_members=validate_claims,
            )
            for raw in sequence(document.require("relations"))
            if (row := table(raw))
        )
        return cls(nets, relations, validate_claims=validate_claims)


def _member_location(
    source: Path | None,
    relation_index: int,
    relation: Relation,
    member_index: int,
    selector: str,
    pin: str = "",
) -> str:
    prefix = str(source) + ":" if source is not None else ""
    selected = f"{selector} -> {pin}" if pin else selector
    return (
        f"{prefix}relations[index={relation_index}].members[{member_index}] "
        f"(relation {relation.id.value}; {selected})"
    )
