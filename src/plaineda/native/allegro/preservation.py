"""Closed preservation audit separates modeled state from proven native defaults."""

from dataclasses import dataclass
from enum import StrEnum

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.native.allegro import (
    automatic_keepouts,
    boundaries,
    electrical,
    foreign_attachments,
    layer_coverage,
    layer_state,
    materials,
    step,
    vias,
)
from plaineda.native.allegro.attachment_reader import Attachment
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import Foreign, NativeObject, Observation
from plaineda.native.allegro.source_reader import Decoded


class Classification(StrEnum):
    EXACT = "SUPPORTED_EXACT"
    CANONICALIZED = "SUPPORTED_CANONICALIZED"
    DERIVED = "DERIVED"
    DEFAULT = "DEFAULT"
    EPHEMERAL = "NATIVE_EPHEMERAL"
    UNSUPPORTED = "UNSUPPORTED_HARD_FAIL"


@dataclass(frozen=True)
class Surface:
    name: str
    classification: Classification
    reason: str

    def document(self) -> Table:
        return table(
            freeze(
                {
                    "surface": self.name,
                    "classification": self.classification.value,
                    "reason": self.reason,
                }
            )
        )


@dataclass(frozen=True)
class Audit:
    surfaces: tuple[Surface, ...]

    @property
    def complete(self) -> bool:
        return all(item.classification is not Classification.UNSUPPORTED for item in self.surfaces)

    def document(self) -> Table:
        return Table(
            (
                ("complete", self.complete),
                ("schema", "plaineda/native-preservation/1"),
                ("surfaces", tuple(item.document() for item in self.surfaces)),
            )
        )

    def require(self, diagnostics: str = "") -> None:
        missing = next(
            (item for item in self.surfaces if item.classification is Classification.UNSUPPORTED),
            None,
        )
        if missing is not None:
            raise PlainEDAError(
                "NATIVE_PRESERVATION_UNAVAILABLE",
                missing.reason,
                missing.name,
                f"See the complete preservation audit in {diagnostics}." if diagnostics else "",
            )


MODELED_PARAMETERS = frozenset(
    {
        "customSmooth",
        "shapeStatic",
        "shapeDynamic",
        "fillet",
        "testprep",
        "paramDisplay",
        "paramTextGroup",
        "paramTextBlock",
    }
)
DESIGN_FIELDS = frozenset({"objType", "units", "accuracy", "DBUperUU", "bBox"})
ROOT_FIELDS = frozenset(
    {
        "objType",
        "readOnly",
        "prop",
        "bBox",
        "padstacks",
        "pins",
        "text",
        "symdefs",
        "nets",
        "ecsets",
        "drcs",
        "drcState",
    }
)


def audit(
    original: Observation,
    decoded: Decoded,
    baseline: Observation,
    attachments: tuple[Attachment, ...],
    defaults: tuple[Attachment, ...],
    *,
    step_verification: step.Verified | None = None,
    via_verification: vias.Verified | None = None,
    quickview_graph_regenerated: bool = False,
    quickview_json_reconstruction: object | None = None,
    source_digest: str | None = None,
) -> Audit:
    """Only a fresh same-profile baseline can establish an unmodeled DEFAULT.

    Native handles and unknown values are never erased to manufacture equality.
    A nondefault unmodeled parameter, relation or foreign payload remains a
    required capability failure even if the modeled rebuild would look correct.
    """
    result: list[Surface] = []
    try:
        electrical.inventory(original)
    except PlainEDAError:
        result.append(
            Surface(
                "electrical.inventory",
                Classification.UNSUPPORTED,
                "Root net acquisition is incomplete or inconsistent with observed named nets.",
            )
        )
    else:
        result.append(
            Surface(
                "electrical.inventory",
                Classification.EXACT,
                "Root net inventory includes every independently observed named net exactly once.",
            )
        )
    if decoded.sources.vias or any(
        item.attributes.get("objType") == "via" for item in original.objects
    ):
        complete_vias = via_verification is not None
        if via_verification is not None:
            owners = dict(decoded.locators)
            if (
                via_verification.source != original
                or via_verification.units != decoded.sources.units
                or via_verification.values != decoded.sources.vias
                or via_verification.recipes != decoded.sources.padstacks
                or via_verification.owners
                != tuple((via.id, owners[via.id]) for via in decoded.sources.vias)
            ):
                raise PlainEDAError(
                    "NATIVE_VIA_PROOF_MISMATCH", "Via proof belongs to another source snapshot."
                )
        result.append(
            Surface(
                "via.instance_geometry",
                Classification.DERIVED if complete_vias else Classification.UNSUPPORTED,
                "Complete Via bounds and effective pad fields/curves agree with "
                "independent reconstruction."
                if complete_vias
                else "Via instance geometry needs complete independent reconstruction comparison.",
            )
        )
    if "step_mappings" not in dict(original.inventory):
        result.append(
            Surface(
                "step",
                Classification.UNSUPPORTED,
                "The observation lacks complete STEP association acquisition.",
            )
        )
    root = original.object(original.root)
    for key, value in root.attributes.entries:
        if key in ROOT_FIELDS:
            continue
        if key in boundaries.LAYERS:
            if boundaries.derived(original, decoded, key):
                result.append(
                    Surface(
                        "root." + key,
                        Classification.DERIVED,
                        "Exact native index of its unique canonical boundary.",
                    )
                )
                continue
            if value is None and boundaries.owner(original, decoded, key) is not None:
                result.append(
                    Surface(
                        "root." + key,
                        Classification.UNSUPPORTED,
                        "A canonical boundary lacks its required native root index.",
                    )
                )
                continue
        if key == "xnet" and value is not None and electrical.duplicate_xnet_index(original):
            result.append(
                Surface(
                    "root.xnet",
                    Classification.DERIVED,
                    "Exact duplicate of the net inventory, with unique ordered self-xnet members.",
                )
            )
            continue
        result.append(
            Surface(
                "root." + key,
                Classification.DEFAULT if value is None else Classification.UNSUPPORTED,
                "Absent native relation."
                if value is None
                else "A persistent native relation has no canonical owner.",
            )
        )
    baseline_parameters = dict(baseline.parameters)
    modeled_layers = layer_coverage.classified(
        original, baseline, decoded.sources.technology, decoded.sources.units
    )
    palette = layer_state.palette(original)
    palette_owned = palette is not None and palette == (
        decoded.sources.settings.display.palette or layer_state.profile().palette
    )
    result.append(
        Surface(
            "display.palette",
            Classification.EXACT if palette_owned else Classification.UNSUPPORTED,
            "Complete RGB palette and background are owned by the typed display settings."
            if palette_owned
            else "Complete native RGB palette and background acquisition is missing or differs.",
        )
    )
    for name, record in original.parameters:
        if (
            name in MODELED_PARAMETERS
            or name in modeled_layers
            or name.startswith(("paramTextBlock:", "shapeDynamic:etch/"))
        ):
            result.append(
                Surface(
                    "parameter." + name,
                    Classification.EXACT,
                    "Validated by its typed semantic reader and native persistence gate.",
                )
            )
            continue
        reference = baseline_parameters.get(name)
        entries = tuple(
            (key, value)
            for key, value in record.entries
            if not (name == "paramDesign" and key in DESIGN_FIELDS)
        )
        expected = (
            tuple(
                (key, value)
                for key, value in reference.entries
                if not (name == "paramDesign" and key in DESIGN_FIELDS)
            )
            if reference
            else ()
        )
        if entries == expected and reference is not None:
            result.append(
                Surface(
                    "parameter." + name,
                    Classification.DEFAULT,
                    "Exact same-profile fresh design default.",
                )
            )
        else:
            result.append(
                Surface(
                    "parameter." + name,
                    Classification.UNSUPPORTED,
                    "Unmodeled native parameter differs from the fresh profile default.",
                )
            )
    semantic_owners = {locator for _, locator in decoded.locators}
    derived = automatic_keepouts.verify(original, decoded.sources.units)
    semantic_owners |= set(derived.members)
    diagnostic = {item.locator for item in related(root.attributes.get("drcs"), original)}

    def covered(item: NativeObject, trail: frozenset[str] = frozenset()) -> bool:
        if item.locator in trail:
            raise PlainEDAError(
                "NATIVE_PARENT_CYCLE", "Native preservation ownership has a cycle.", item.locator
            )
        kind = item.attributes.get("objType")
        if kind in {"net", "branch"}:
            children = related(
                item.attributes.get("branches" if kind == "net" else "children"), original
            )
            return (
                all(covered(child, trail | {item.locator}) for child in children)
                if children
                else item.locator in semantic_owners
            )
        if item.locator in semantic_owners or item.locator in diagnostic:
            return True
        parent = item.attributes.get("parent")
        if not isinstance(parent, Foreign):
            return False
        owner = original.object(parent.representation)
        # Electrical aggregates also point down to their members. Walking
        # from an unknown member up to its branch and back down creates an
        # artificial traversal cycle, and a named net cannot own unmodeled
        # physical children merely because its own dictionary is modeled.
        return owner.attributes.get("objType") not in {"net", "branch"} and covered(
            owner, trail | {item.locator}
        )

    for selected in original.selected:
        if not isinstance(selected, Foreign):
            raise PlainEDAError("INVALID_NATIVE_SELECTION", "Unclassified native selection member.")
        item = original.object(selected.representation)
        ok = covered(item)
        result.append(
            Surface(
                "object." + item.locator,
                Classification.EXACT if ok else Classification.UNSUPPORTED,
                "Typed semantic owner or independently verified derived child."
                if ok
                else "A selected persistent object has no canonical semantic owner.",
            )
        )
    verified_caches: set[str] = set()
    if step_verification is not None:
        source_assets = {(asset.id, asset.path, asset.sha256) for asset in decoded.sources.assets}
        proof_assets = {(asset.id, asset.path, asset.sha256) for asset in step_verification.assets}
        if step_verification.source != decoded.sources.step or source_assets != proof_assets:
            raise PlainEDAError(
                "NATIVE_STEP_PROOF_MISMATCH",
                "STEP comparison does not belong to the observed source.",
            )
        step.bind(
            original,
            decoded.sources.units,
            step.Recovered(decoded.sources.step, decoded.sources.assets),
            (),
        )
        verified_caches = {
            "3D:" + model.file + "/" + cache
            for model in step.inventory(original, decoded.sources.units).models
            for cache in ("ACIS", "HOOPS")
        }
    default_attachments = {item.name: item for item in defaults}
    declared = dict(original.inventory).get("attachments")
    declared_names = (
        {item for item in declared if isinstance(item, str)}
        if isinstance(declared, tuple)
        else set[str]()
    )
    if declared_names != {item.name for item in attachments}:
        raise PlainEDAError(
            "NATIVE_ATTACHMENT_SET_MISMATCH", "Attachment payload consultation is incomplete."
        )
    owned_attachments: frozenset[str] = frozenset()
    for attachment in attachments:
        name = attachment.name
        reference = default_attachments.get(name)
        classification = Classification.UNSUPPORTED
        reason = "A foreign payload has no characterized canonical owner or default proof."
        if name in owned_attachments:
            classification, reason = (
                Classification.EXACT,
                "Validated narrow native identity/curve witnesses.",
            )
        elif name in verified_caches:
            classification, reason = (
                Classification.DERIVED,
                "Mapped model recovered through public attachment-only STEP export; "
                "independently reconstructed analytic geometry and topology compared completely "
                "within the characterized profile.",
            )
        elif attachment.file is None:
            reason = "Public APIs did not materialize this payload; no owner is established."
        elif name == "ALLEGRO_DESIGN_WAS_LAST_SAVED":
            payload = attachment.file.read_bytes()
            if foreign_attachments.last_save_provenance(payload):
                classification, reason = (
                    Classification.EPHEMERAL,
                    "Native last-save release/date provenance.",
                )
        elif foreign_attachments.generated_preview(
            name, attachment.file.read_bytes(), original, decoded
        ):
            classification, reason = (
                Classification.DERIVED,
                "Generated preview content agrees with typed artwork, pin ownership, text "
                "values/layers, units and family; text glyph points are regenerated render cache.",
            )
        elif name == "_QuickViewJson" and quickview_json_reconstruction is not None:
            applies = getattr(quickview_json_reconstruction, "applies", None)
            if callable(applies) and applies(source_digest, original, decoded, attachment):
                classification, reason = (
                    Classification.DERIVED,
                    "A source-only reconstruction and independent reopen reproduced the complete "
                    "QuickViewJson bytes, label, row order, rendered fields, revision and "
                    "protected flag for this input source.",
                )
            else:
                reason = (
                    "A QuickViewJson reconstruction proof is not bound to this input attachment, "
                    "source snapshot or reopened candidate."
                )
        elif name == "_QuickViewJson":
            reason = (
                "The direct QuickViewJson matcher did not establish complete payload equality and "
                "no bound source-only reconstruction proof is available."
            )
        elif name == "_QuickViewGraph" and quickview_graph_regenerated:
            classification, reason = (
                Classification.DERIVED,
                "A private Allegro no-op save removed this legacy attachment and generated a "
                "QuickViewJson preview that matched the independently decoded source; the "
                "saved source facts also matched without normalization.",
            )
        elif (
            reference is not None
            and reference.file is not None
            and (attachment.protected, attachment.revision)
            == (
                reference.protected,
                reference.revision,
            )
        ):
            if name == "CMFDBAttachment":
                actual_library = materials.read(attachment.file.read_bytes())
                factory_library = materials.read(reference.file.read_bytes())
                if actual_library.delta(factory_library) == decoded.sources.materials:
                    classification, reason = (
                        Classification.EXACT
                        if decoded.sources.materials.materials or decoded.sources.materials.removed
                        else Classification.DEFAULT,
                        "Complete typed material tables are reconstructed from profile defaults "
                        "plus authored overrides and tombstones.",
                    )
            elif (
                typed_default := foreign_attachments.default_state(
                    name, attachment.file.read_bytes()
                )
            ) is not None and typed_default == foreign_attachments.default_state(
                name, reference.file.read_bytes()
            ):
                classification, reason = (
                    Classification.DEFAULT,
                    "Complete characterized payload grammar equals the fresh native default.",
                )
        result.append(Surface("attachment." + name, classification, reason))
    return Audit(tuple(result))
