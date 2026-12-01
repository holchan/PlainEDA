"""Typed product operations and explicit source capabilities, independent of CLI parsing."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import cached_property, lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from plaineda.board.model import Board
    from plaineda.schematic.hierarchy import FlatConnectivity
    from plaineda.schematic.model import Schematic

from typing import Literal

from plaineda.capture.ports import CaptureBindings
from plaineda.core.comparison import Change, compare
from plaineda.core.composition import Origin, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, dumps, freeze, table
from plaineda.core.package_layout import PackageLayout
from plaineda.core.project import Project, load_project, project_at_root
from plaineda.core.provenance import Provenance, explain
from plaineda.core.resolution import Resolver
from plaineda.core.source_clone import DocumentRewriter
from plaineda.core.source_graph import Snapshot, SourceGraph
from plaineda.core.source_reference import ReferenceProvider, ReferenceRequest
from plaineda.core.values import CanonicalPath, EntityId, Units
from plaineda.core.workspace import Workspace


@dataclass(frozen=True)
class Context:
    resolver: Resolver
    workspace: Workspace | None = None
    project: Project | None = None

    def state(self, destination: Path) -> Path:
        return state_directory(self.workspace, destination)

    def writable(self, destination: Path) -> None:
        if self.workspace is None:
            return
        resolved_destination = destination.resolve()
        for mount in self.workspace.mounts:
            if not mount.read_only:
                continue
            mount_root = (self.workspace.root / mount.path).resolve()
            if resolved_destination.is_relative_to(mount_root) or mount_root.is_relative_to(
                resolved_destination
            ):
                raise PlainEDAError(
                    "READ_ONLY_LIBRARY",
                    "The destination overlaps a read-only library mount.",
                    str(destination),
                    "Select an output outside read-only mounts or change the explicit mount "
                    "configuration.",
                )


def state_directory(workspace: Workspace | None, destination: Path) -> Path:
    if (
        workspace is not None
        and workspace.root.anchor.lower() == destination.absolute().anchor.lower()
    ):
        return workspace.root / workspace.paths.state
    return destination.absolute().parent / ".plaineda"


@dataclass(frozen=True)
class BuildControls:
    """Currently exposed native build controls; each descriptor declares supported names."""

    product: str | None = None
    curve_tolerance: Decimal | None = None
    native_name: str | None = None
    jobs: int = 1

    def __post_init__(self) -> None:
        if type(self.jobs) is not int or not 1 <= self.jobs <= 8:
            raise PlainEDAError(
                "INVALID_WORKER_COUNT",
                "Select between one and eight isolated native workers.",
                "jobs",
            )

    @property
    def selected(self) -> frozenset[str]:
        return frozenset(
            name
            for name, value, default in (
                ("product", self.product, None),
                ("curve_tolerance", self.curve_tolerance, None),
                ("native_name", self.native_name, None),
                ("jobs", self.jobs, 1),
            )
            if value != default
        )


@dataclass(frozen=True)
class BuildRequest:
    source: Path
    output: Path | None = None
    replace: bool = False
    cadence_root: Path | None = None
    timeout: int = 120
    controls: BuildControls = BuildControls()


@dataclass(frozen=True)
class ExtractRequest:
    native: Path
    output: Path | None = None
    replace: bool = False
    cadence_root: Path | None = None
    timeout: int = 120
    product: str | None = None
    unit: str | None = None
    accuracy: int | None = None
    mode: Literal["normal", "debug"] = "normal"
    artifact_tier: Literal["minimal", "diagnostics", "full"] | None = None
    keep: bool = False

    def __post_init__(self) -> None:
        if self.mode not in {"normal", "debug"}:
            raise PlainEDAError(
                "EXTRACTION_MODE_INVALID",
                "Select the normal or debug extraction mode.",
                str(self.mode),
            )
        if self.artifact_tier not in {None, "minimal", "diagnostics", "full"}:
            raise PlainEDAError(
                "EXTRACTION_ARTIFACT_TIER_INVALID",
                "Choose minimal, diagnostics, or full artifact retention.",
                str(self.artifact_tier),
            )

    @property
    def destination(self) -> Path:
        if self.output is None:
            raise PlainEDAError(
                "DESTINATION_REQUIRED",
                "Extraction needs an explicit output or a selected Workspace.",
                "output",
                "Pass --output PATH or select a Workspace with --workspace PATH.",
            )
        return self.output


@dataclass(frozen=True)
class EditRequest:
    source: Path
    owner: Path | None = None
    artwork: str | None = None
    transport: Path | None = None


@dataclass(frozen=True)
class CreateRequest:
    name: str
    output: Path | None = None
    identity: str | None = None
    template: Path | None = None
    unit: str | None = None
    accuracy: int | None = None

    def __post_init__(self) -> None:
        if not self.name.strip() or any(ord(char) < 32 or ord(char) == 127 for char in self.name):
            raise PlainEDAError("INVALID_NAME", "Choose a nonempty readable source name.", "name")


DEFAULT_CREATION_UNITS = Units("mm", 4)


def creation_units(request: CreateRequest, inherited: Units | None = None) -> Units:
    """Resolve independently selected creation dimensions without losing omission."""
    base = inherited or DEFAULT_CREATION_UNITS
    return Units(
        request.unit if request.unit is not None else base.name,
        request.accuracy if request.accuracy is not None else base.accuracy,
    )


def creation_dimensions_selected(request: CreateRequest) -> bool:
    return request.unit is not None or request.accuracy is not None


def require_template_creation_units(request: CreateRequest, inherited: Units, domain: str) -> Units:
    """Validate a template override before any destination publication begins."""
    target = creation_units(request, inherited)
    if creation_dimensions_selected(request) and target != inherited:
        raise PlainEDAError(
            "CREATION_TEMPLATE_DIMENSIONS_UNSUPPORTED",
            f"{domain.title()} template dimensional overrides are unsupported; omit "
            "--unit and --accuracy to inherit the template dimensions.",
            f"{domain}.template.units",
            "Use an existing source conversion operation before creating from this template.",
        )
    return target


def creation_destination(
    request: CreateRequest, context: Context, domain: str, *, library: bool, package: bool = False
) -> Path:
    if request.output is not None:
        destination = request.output
    else:
        workspace = context.workspace
        if workspace is None:
            raise PlainEDAError(
                "DESTINATION_REQUIRED",
                "Select --output PATH or initialize a workspace.",
                remedy="Use plaineda init to choose a workspace, or pass an explicit destination.",
            )
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", request.name).strip(".-").lower()
        slug = slug or hashlib.sha256(request.name.encode("utf-8")).hexdigest()[:16]
        try:
            CanonicalPath(slug)
        except PlainEDAError:
            slug = "source-" + hashlib.sha256(request.name.encode("utf-8")).hexdigest()[:16]
        directory = (
            workspace.root
            / (workspace.paths.library if library else workspace.paths.design)
            / domain
            / slug
        )
        destination = directory if package else directory / (domain + ".toml")
    context.writable(destination)
    return destination


def extraction_destination(native: Path, context: Context, domain: str) -> Path:
    """Use the established package location for a native extraction in a Workspace."""
    if domain not in {"footprint", "symbol", "schematic", "board"}:
        raise PlainEDAError(
            "EXTRACTION_DESTINATION_UNSUPPORTED",
            "No default Workspace location is defined for this extracted source type.",
            domain,
            "Pass --output PATH to select its destination explicitly.",
        )
    return creation_destination(
        CreateRequest(native.stem),
        context,
        domain,
        library=domain in {"footprint", "symbol"},
        package=True,
    )


@dataclass(frozen=True)
class Loaded:
    domain: str
    document: Table
    semantic: Table
    snapshot: Snapshot
    origins: tuple[Origin, ...] = ()
    source_type: str = ""
    path: Path | None = None
    graph: SourceGraph | None = field(default=None, compare=False, repr=False)
    inspection: Table | Callable[[], Table] | None = None
    design_semantics: tuple[tuple[Literal["schematic", "board"], Table], ...] = ()

    @cached_property
    def display(self) -> Table:
        if callable(self.inspection):
            return self.inspection()
        return self.inspection if self.inspection is not None else self.document


@dataclass(frozen=True)
class Result:
    path: Path
    document: Table


@dataclass(frozen=True)
class FieldReading:
    """A read-only value with controlling origins, an optional unit and coordinate frame."""

    value: Value
    origins: tuple[Provenance, ...]
    unit: str = ""
    frame: str = ""


@dataclass(frozen=True)
class SourceType:
    schema: str
    domain: str = ""

    def matches(self, document: Table) -> bool:
        return document.get("schema") == self.schema and (
            not self.domain or document.get("domain") == self.domain
        )


type Loader = Callable[[Path, Context, SourceGraph], Loaded]
type Builder = Callable[[BuildRequest, Context, Loaded], Result]
type Extractor = Callable[[ExtractRequest, Context], Result]
type Editor = Callable[[EditRequest, Context, Loaded], Result]
type Creator = Callable[[CreateRequest, Context], Result]
type Summarizer = Callable[[Loaded], tuple[tuple[str, str], ...]]
type Explainer = Callable[[Loaded, tuple[str, ...]], tuple[Provenance, ...]]
type Reader = Callable[[Loaded, tuple[str, ...]], FieldReading | None]
type Differ = Callable[[Loaded, Loaded], tuple[Change, ...] | None]


@dataclass(frozen=True)
class Descriptor:
    id: str
    domain: str
    sources: tuple[SourceType, ...]
    load: Loader
    build: Builder | None = None
    extract: Extractor | None = None
    edit: Editor | None = None
    create: Creator | None = None
    native_inputs: tuple[str, ...] = ()
    native_outputs: tuple[str, ...] = ()
    directory_output: bool = False
    manifests: tuple[str, ...] = ()
    build_controls: frozenset[str] = frozenset()
    container: str = ""
    summary: Summarizer | None = None
    provenance: Explainer | None = None
    reference: ReferenceProvider | None = None
    debug_extraction: bool = False
    read: Reader | None = None
    differ: Differ | None = None

    @property
    def operations(self) -> tuple[str, ...]:
        return (
            "validate",
            "inspect",
            "graph",
            "refs",
            "why",
            "diff",
            *(
                name
                for name, operation in (
                    ("new", self.create),
                    ("build", self.build),
                    ("extract", self.extract),
                    ("edit", self.edit),
                )
                if operation is not None
            ),
        )

    def require(self, operation: str) -> None:
        if getattr(self, operation, None) is None:
            remedy = (
                f"Select the containing {self.container} source."
                if self.container
                else "Consult reference and choose an operation supported by this source type."
            )
            raise PlainEDAError(
                "OPERATION_UNSUPPORTED",
                f"{self.id.title()} does not support {operation}.",
                self.id,
                remedy,
            )


class Registry:
    """A small immutable registry of the existing product's explicit capabilities."""

    def __init__(self, descriptors: tuple[Descriptor, ...]):
        names: set[str] = set()
        schemas: list[SourceType] = []
        natives: set[str] = set()
        for descriptor in descriptors:
            if descriptor.id in names:
                raise PlainEDAError(
                    "DUPLICATE_DOMAIN_DESCRIPTOR",
                    "Source descriptor IDs must be unique.",
                    descriptor.id,
                )
            names.add(descriptor.id)
            for source_type in descriptor.sources:
                if any(
                    previous.schema == source_type.schema
                    and (
                        not previous.domain
                        or not source_type.domain
                        or previous.domain == source_type.domain
                    )
                    for previous in schemas
                ):
                    raise PlainEDAError(
                        "DUPLICATE_SOURCE_DESCRIPTOR",
                        "Source schema selectors overlap.",
                        source_type.schema,
                    )
                schemas.append(source_type)
            for suffix in descriptor.native_inputs:
                if suffix != suffix.lower() or not suffix.startswith(".") or suffix in natives:
                    raise PlainEDAError(
                        "DUPLICATE_NATIVE_DESCRIPTOR",
                        "Native suffixes must be unique lower-case extensions.",
                        suffix,
                    )
                natives.add(suffix)
            if descriptor.native_inputs and descriptor.extract is None:
                raise PlainEDAError(
                    "INVALID_DOMAIN_DESCRIPTOR",
                    "Native inputs require an extraction operation.",
                    descriptor.id,
                )
        self.descriptors = descriptors

    def explain(self, loaded: Loaded, path: tuple[str, ...]) -> tuple[Provenance, ...]:
        if loaded.graph is None or loaded.path is None:
            raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Provenance requires a source closure.")
        descriptor = self.descriptor(loaded.source_type)
        if descriptor.provenance is not None:
            return descriptor.provenance(loaded, path)
        return explain(loaded.graph, loaded.graph.document(loaded.path), path, loaded.path)

    def read(self, loaded: Loaded, path: tuple[str, ...]) -> FieldReading:
        """Read a resolved field without expanding its sparse source representation."""
        loaded.snapshot.verify()
        descriptor = self.descriptor(loaded.source_type)
        result = descriptor.read(loaded, path) if descriptor.read is not None else None
        if result is None:
            selected = lookup(
                loaded.document if callable(loaded.inspection) else loaded.display, path
            )
            if selected is None:
                raise PlainEDAError(
                    "FIELD_NOT_FOUND", "Resolved field does not exist.", ".".join(path)
                )
            result = FieldReading(selected, self.explain(loaded, path))
        loaded.snapshot.verify()
        return result

    def descriptor(self, identity: str) -> Descriptor:
        for descriptor in self.descriptors:
            if descriptor.id == identity:
                return descriptor
        raise PlainEDAError("UNKNOWN_SOURCE_TYPE", "Unknown source descriptor.", identity)

    @property
    def domains(self) -> tuple[str, ...]:
        return tuple(sorted({descriptor.domain for descriptor in self.descriptors}))

    def describe(self, domain: str) -> Table:
        from plaineda.core.document import freeze, table

        return table(
            freeze(
                {
                    "domain": domain,
                    "sources": [
                        {
                            "type": item.id,
                            "schemas": [source.schema for source in item.sources],
                            "operations": item.operations,
                            "native_inputs": item.native_inputs,
                            "native_outputs": item.native_outputs,
                            "container": item.container,
                        }
                        for item in self.descriptors
                        if item.domain == domain
                    ],
                }
            )
        )

    def reference(self, domain: str, request: ReferenceRequest) -> Table:
        descriptor = self.descriptor(domain)
        provider = descriptor.reference
        if provider is None:
            raise PlainEDAError(
                "REFERENCE_UNAVAILABLE", "The domain has no source reference provider.", domain
            )
        value = provider(request)
        if request.format is not None:
            actual = "json-schema" if value.get("$schema") is not None else "typed"
            if request.format != actual:
                raise PlainEDAError(
                    "INVALID_REFERENCE_REQUEST",
                    "The selected source does not provide the requested reference format.",
                    request.schema or domain,
                )
        return value

    def detect(self, document: Table) -> Descriptor:
        for descriptor in self.descriptors:
            if any(source_type.matches(document) for source_type in descriptor.sources):
                return descriptor
        raise PlainEDAError(
            "UNKNOWN_SCHEMA",
            "Select a supported canonical source.",
            str(document.get("schema", "")),
            "Use reference to inspect available source types.",
        )

    def create(self, domain: str, request: CreateRequest, context: Context) -> Result:
        descriptor = self.descriptor(domain)
        operation = descriptor.create
        descriptor.require("create")
        if operation is None:
            raise PlainEDAError(
                "INVALID_DOMAIN_DESCRIPTOR", "Creation operation is missing.", domain
            )
        return operation(request, context)

    def load(self, source: Path, context: Context, *, portable: bool = False) -> Loaded:
        graph = context.resolver.source_graph(portable=portable)
        path = self._manifest(source, context, graph)
        return self._load_manifest(path, context, graph)

    def dependencies(self, source: Path, context: Context, *, portable: bool = False) -> Loaded:
        """Read declared inputs independently of cross-domain assembly agreement."""
        from plaineda.board.source import data as board_state
        from plaineda.project.sources import read
        from plaineda.schematic.comparison import state as schematic_state

        graph = context.resolver.source_graph(portable=portable)
        path = self._manifest(source, context, graph)
        project = project_at_root(path, graph)
        if project is None:
            return self._load_manifest(path, context, graph)
        sources = read(project, graph)
        designs: list[tuple[Literal["schematic", "board"], Table]] = []
        if sources.schematic is not None:
            designs.append(("schematic", schematic_state(sources.schematic)))
        if sources.board is not None:
            designs.append(("board", board_state(sources.board)))
        document = graph.resolve_table(path, allow_compose=False)
        return Loaded(
            "project",
            document,
            document,
            graph.snapshot(),
            source_type="project",
            path=path,
            graph=graph,
            design_semantics=tuple(designs),
        )

    def validate(
        self, source: Path, context: Context, *, portable: bool = False
    ) -> Loaded | CapturedProject:
        graph = context.resolver.source_graph(portable=portable)
        path = self._manifest(source, context, graph)
        project = project_at_root(path, graph)
        if project is not None:
            return _capture_project(project, graph)
        return self._load_manifest(path, context, graph)

    def _manifest(
        self, source: Path, context: Context, graph: SourceGraph, *, domain: str | None = None
    ) -> Path:
        path = context.resolver.select(source, graph)
        if path.is_dir():
            manifests = {
                path / name
                for descriptor in self.descriptors
                if domain is None or descriptor.domain == domain
                for name in descriptor.manifests
            }
            candidates: set[Path] = set()
            for manifest in manifests:
                if graph.observe(manifest, allow_absent=True) != "absent":
                    candidates.add(manifest)
            if len(candidates) != 1:
                raise PlainEDAError(
                    "SOURCE_MANIFEST_REQUIRED",
                    "Select one explicit source manifest.",
                    str(path),
                    "Pass the artifact's TOML file instead of its directory.",
                )
            path = next(iter(candidates))
        return path.resolve()

    def _load_manifest(self, path: Path, context: Context, graph: SourceGraph) -> Loaded:
        descriptor = self.detect(graph.resolve_table(path))
        result = descriptor.load(path, context, graph)
        # Capability identity is owned by the registry, not by a loader's spelling.
        return Loaded(
            result.domain,
            result.document,
            result.semantic,
            result.snapshot,
            result.origins,
            descriptor.id,
            path,
            graph,
            result.inspection,
        )

    def _expected(self, descriptor: Descriptor, domain: str | None) -> None:
        if domain is not None and descriptor.domain != domain:
            raise PlainEDAError(
                "SOURCE_DOMAIN_MISMATCH",
                "Select a source in the requested domain.",
                domain,
                "Use the common operation to detect the source type automatically.",
            )

    def build(
        self, request: BuildRequest, context: Context, *, domain: str | None = None
    ) -> Result:
        value = self.load(request.source, context)
        descriptor = self.descriptor(value.source_type)
        self._expected(descriptor, domain)
        operation = descriptor.build
        descriptor.require("build")
        if operation is None:
            raise PlainEDAError(
                "INVALID_DOMAIN_DESCRIPTOR", "Build operation is missing.", descriptor.id
            )
        unsupported = request.controls.selected - descriptor.build_controls
        if unsupported:
            raise PlainEDAError(
                "BUILD_CONTROL_UNSUPPORTED",
                "This source type does not support the selected build controls.",
                ", ".join(sorted(unsupported)),
                "Remove these controls or select the matching native target.",
            )
        if (
            request.output is not None
            and request.output.suffix
            and descriptor.native_outputs
            and request.output.suffix.lower() not in descriptor.native_outputs
            and not descriptor.directory_output
        ):
            raise PlainEDAError(
                "NATIVE_OUTPUT_REQUIRED",
                "Select a supported native output type.",
                str(request.output),
            )
        if request.output is not None:
            context.writable(request.output)
        return operation(request, context, value)

    def extract(
        self, request: ExtractRequest, context: Context, *, domain: str | None = None
    ) -> Result:
        descriptor = next(
            (
                item
                for item in self.descriptors
                if request.native.suffix.lower() in item.native_inputs
            ),
            None,
        )
        if descriptor is None:
            raise PlainEDAError(
                "NATIVE_INPUT_REQUIRED",
                "Select a supported native input.",
                str(request.native),
                "Supported extensions: "
                + ", ".join(
                    sorted(suffix for item in self.descriptors for suffix in item.native_inputs)
                ),
            )
        self._expected(descriptor, domain)
        if request.artifact_tier is not None and descriptor.domain != "footprint":
            raise PlainEDAError(
                "EXTRACTION_ARTIFACT_TIER_UNSUPPORTED",
                "Artifact retention tiers are currently supported only for Footprint extraction.",
                descriptor.domain,
            )
        if request.mode == "debug" and not (
            descriptor.domain == "footprint" or descriptor.debug_extraction
        ):
            raise PlainEDAError(
                "EXTRACTION_MODE_UNSUPPORTED",
                "Debug extraction is not supported by this native domain.",
                descriptor.domain,
            )
        if (
            request.unit is not None or request.accuracy is not None or context.project is not None
        ) and (descriptor.domain not in {"footprint", "board"}):
            raise PlainEDAError(
                "EXTRACTION_UNIT_UNSUPPORTED",
                "Project unit preferences and unit/accuracy overrides are supported for "
                "Footprint and Board extraction.",
                descriptor.domain,
            )
        operation = descriptor.extract
        if operation is None:
            descriptor.require("extract")
            raise PlainEDAError("INVALID_DOMAIN_DESCRIPTOR", "Extraction operation is missing.")
        if request.product is not None and "product" not in descriptor.build_controls:
            raise PlainEDAError(
                "BUILD_CONTROL_UNSUPPORTED",
                "This native target does not accept a product selection.",
                descriptor.id,
            )
        destination = request.output
        if destination is None:
            destination = extraction_destination(request.native, context, descriptor.domain)
        context.writable(destination)
        request = replace(request, output=destination)
        return operation(request, context)

    def edit(self, request: EditRequest, context: Context) -> Result:
        value = self.load(request.source, context)
        if request.transport is not None:
            context.writable(request.transport)
        descriptor = self.descriptor(value.source_type)
        operation = descriptor.edit
        descriptor.require("edit")
        if operation is None:
            raise PlainEDAError("INVALID_DOMAIN_DESCRIPTOR", "Editing operation is missing.")
        return operation(request, context, value)

    def diff(
        self, left: Path, right: Path, context: Context, *, domain: str | None = None
    ) -> tuple[Loaded, Loaded, tuple[Change, ...]]:
        def operand(source: Path) -> Loaded:
            graph = context.resolver.source_graph()
            with graph.scope() as scope:
                path = self._manifest(source, context, graph, domain=domain)
                self._expected(self.detect(graph.resolve_table(path)), domain)
                loaded = self._load_manifest(path, context, graph)
            return replace(loaded, snapshot=graph.snapshot(scope))

        before, after = operand(left), operand(right)
        if before.domain != after.domain:
            raise PlainEDAError(
                "SOURCE_DOMAIN_MISMATCH",
                "Compare sources of the same type.",
                f"{before.source_type}, {after.source_type}",
            )
        differ = self.descriptor(before.source_type).differ
        changes = differ(before, after) if differ is not None else None
        if changes is None:
            changes = compare(before.semantic, after.semantic)
        before.snapshot.verify_consistent(after.snapshot)
        return before, after, changes


@lru_cache(maxsize=1)
def registry() -> Registry:
    from plaineda.analysis.application import descriptors as analyses
    from plaineda.board.application import descriptors as boards
    from plaineda.footprint.application import descriptors as footprints
    from plaineda.schematic.application import descriptors as schematics
    from plaineda.symbol.application import descriptors as symbols

    return Registry((*footprints(), *symbols(), *schematics(), *boards(), *analyses()))


def capture_bindings() -> CaptureBindings:
    """Select Capture's runtime connector and semantic projections for a native operation."""
    from plaineda.native.capture.port import connect, schematic_state, symbol_state

    return CaptureBindings(connect, symbol_state, schematic_state)


def create_source(
    request: CreateRequest,
    context: Context,
    *,
    domain: str,
    schema: str,
    blank: Callable[[str, str], Table],
    loader: Callable[[Path, SourceGraph], object],
    rewrite_document: DocumentRewriter,
    layout: Callable[[Path], PackageLayout],
    library: bool,
) -> Result:
    """Share publication mechanics for the existing file-root authoring services."""
    from plaineda.core.library import registration
    from plaineda.core.source_clone import Clone, clone
    from plaineda.core.source_publication import publish

    if domain in {"symbol", "schematic"} and creation_dimensions_selected(request):
        raise PlainEDAError(
            "CREATION_DIMENSIONS_UNSUPPORTED",
            f"{domain.title()} uses a fixed grid; --unit and --accuracy are unsupported.",
            f"{domain}.units",
            "Omit --unit and --accuracy when creating this source type.",
        )
    destination = creation_destination(request, context, domain, library=library)
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", request.name).strip(".-").lower()
    identity = request.identity or domain + ":" + (
        slug or hashlib.sha256(request.name.encode("utf-8")).hexdigest()[:16]
    )
    EntityId(identity)
    resolver = context.resolver
    if request.template is not None:
        graph = resolver.source_graph()
        template = resolver.select(request.template, graph)
        if graph.resolve_table(template).get("schema") != schema:
            raise PlainEDAError(
                "SOURCE_DOMAIN_MISMATCH", "Choose a template of this source type.", schema
            )
        loader(template, graph)
        graph.snapshot().verify()
        candidate = clone(
            graph,
            template,
            destination,
            identity=identity,
            name=request.name,
            owned_directory=layout(destination).bundle,
            rewrite_document=rewrite_document,
        )
    else:
        document = blank(identity, request.name)
        candidate = Clone(
            destination.name,
            ((destination.name, dumps(document).encode("utf-8")),),
            SourceGraph().snapshot(),
        )
    update = None
    for relative, _ in candidate.files:
        context.writable(destination.parent / relative)
    if library and request.output is None and context.workspace is not None:
        logical = identity if identity.startswith(domain + ":") else domain + ":" + identity
        update = registration(
            context.workspace.root / context.workspace.paths.library, logical, destination
        )
    publish(
        candidate, destination, context.state(destination), resolver, loader, registration=update
    )
    return Result(destination, table(freeze({"path": str(destination.resolve()), "created": True})))


def _schematic_footprint(instance: object, symbol: object, override: object = None) -> str:
    from plaineda.schematic.model import Instance, OccurrenceOverride
    from plaineda.symbol.model import Symbol

    assert isinstance(instance, Instance) and isinstance(symbol, Symbol)
    if isinstance(override, OccurrenceOverride):
        for key in ("PCB Footprint", "footprint"):
            raw = override.properties.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
    for key in ("PCB Footprint", "footprint"):
        raw = instance.properties.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return symbol.footprint.strip()


def _project_instance_location(
    graph: SourceGraph,
    schematic_path: Path,
    page_id: str,
    instance_index: int,
) -> str:
    from plaineda.schematic.source import PAGE_SCHEMA

    document = graph.resolve_table(schematic_path, allow_compose=False)
    instance_selector = f"instances[index={instance_index}]"
    query = (
        (instance_selector, "reference")
        if document.get("schema") == PAGE_SCHEMA
        else (f"pages[id={canonical_json(page_id)}]", instance_selector, "reference")
    )
    origins = explain(
        graph,
        document,
        query,
        schematic_path,
    )
    origin = next(
        (
            item
            for item in reversed(origins)
            if (
                item.source
                and instance_selector in item.field
                and item.field[-1:] == ("reference",)
            )
        ),
        None,
    )
    if origin is None:
        raise PlainEDAError(
            "PROVENANCE_UNAVAILABLE",
            "The Schematic instance declaration has no source-graph origin.",
            f"{schematic_path}:{instance_selector}",
        )
    row_end = origin.field.index(instance_selector) + 1
    return f"{origin.source}:{'.'.join(origin.field[:row_end])}"


@dataclass(frozen=True)
class CapturedProject:
    project: Project
    schematic: Schematic
    board: Board
    schematic_path: Path
    board_path: Path
    occurrence_references: tuple[tuple[tuple[str, ...], str], ...]
    connectivity: FlatConnectivity
    report: Table


def validate_project(project_path: Path, context: Context, *, portable: bool = False) -> Table:
    """Load Schematic and Board from a Project and verify cross-domain consistency."""
    graph = context.resolver.source_graph(portable=portable)
    return capture_project(project_path, graph).report


def capture_project(project_path: Path, graph: SourceGraph) -> CapturedProject:
    """Validate both domains using only the operation's guarded source graph."""
    return _capture_project(load_project(project_path, graph), graph)


def _capture_project(project: Project, graph: SourceGraph) -> CapturedProject:
    from plaineda.footprint.contacts import Pin as FootprintPin
    from plaineda.project.sources import read
    from plaineda.schematic import connectivity, hierarchy
    from plaineda.schematic.model import primitive_for, symbol_for

    if project.schematic is None or project.board is None:
        raise PlainEDAError(
            "PROJECT_CROSS_DOMAIN_INCOMPLETE",
            "Project must declare both 'schematic' and 'board' paths for cross-domain validation.",
            str(project.path),
        )
    sources = read(project, graph)
    schematic, board = sources.schematic, sources.board
    schematic_path, board_path = sources.schematic_path, sources.board_path
    if schematic is None or board is None or schematic_path is None or board_path is None:
        raise PlainEDAError(
            "PROJECT_CROSS_DOMAIN_INCOMPLETE",
            "Project must declare both 'schematic' and 'board' paths for cross-domain validation.",
            str(project.path),
        )

    from plaineda.schematic.model import Bus
    from plaineda.symbol.model import Symbol, select_mapping

    occurrences = hierarchy.occurrence_paths(schematic)
    overrides = {override.path: override for override in schematic.occurrence_overrides}
    sch_footprints: dict[str, str] = {}
    sch_component_occurrences: dict[str, tuple[str, ...]] = {}
    sch_pins: dict[str, set[str]] = {}
    sch_unmapped_pins: dict[str, list[str]] = {}
    sch_symbols: dict[str, Symbol] = {}
    seen_units: dict[str, set[tuple[str, str, str]]] = {}
    occ_refdes_map: dict[tuple[str, ...], str] = {}
    scalar_pin_keys: set[tuple[str, str, str]] = set()
    for occ_path, instance in occurrences.items():
        if instance is None or not primitive_for(instance, schematic):
            continue
        occ_override = overrides.get(occ_path)
        refdes = (
            occ_override.reference
            if occ_override is not None and occ_override.reference is not None
            else instance.reference
        )
        occ_refdes_map[occ_path] = refdes
        sch_component_occurrences.setdefault(refdes, occ_path)
        symbol = symbol_for(instance, schematic.instance_definitions(instance))
        prev_symbol = sch_symbols.get(refdes)
        if prev_symbol is not None and prev_symbol != symbol:
            raise PlainEDAError(
                "PROJECT_COMPONENT_DUPLICATE",
                f"Multiple primitive schematic occurrences from distinct symbols "
                f"({prev_symbol.id!r} vs {symbol.id!r}) share refdes {refdes!r}.",
                refdes,
            )
        sch_symbols[refdes] = symbol
        selected_mapping = select_mapping(symbol, instance.unit, instance.device)
        unit_key = (
            symbol.id,
            instance.unit,
            selected_mapping.designator if selected_mapping is not None else "",
        )
        if unit_key in seen_units.setdefault(refdes, set()):
            raise PlainEDAError(
                "PROJECT_COMPONENT_DUPLICATE",
                f"Multiple primitive schematic occurrences share refdes {refdes!r}.",
                refdes,
            )
        seen_units[refdes].add(unit_key)
        fp = _schematic_footprint(instance, symbol, occ_override)
        prev_fp = sch_footprints.get(refdes, "")
        if fp and prev_fp and fp != prev_fp:
            raise PlainEDAError(
                "PROJECT_FOOTPRINT_MISMATCH",
                f"Component {refdes} has conflicting footprints across schematic units: "
                f"{prev_fp!r} vs {fp!r}.",
                refdes,
            )
        if fp:
            sch_footprints[refdes] = fp
        view = next(
            v
            for u in symbol.units
            if u.id == instance.unit
            for v in u.views
            if v.name == instance.view
        )
        mapping_numbers = dict(selected_mapping.numbers) if selected_mapping is not None else {}
        excluded_positions: set[int] = (
            set(selected_mapping.excluded) if selected_mapping is not None else set()
        )
        inst_pin_ov = {p.pin: p for p in instance.pins}
        pins = sch_pins.setdefault(refdes, set())
        unmapped_pins = sch_unmapped_pins.setdefault(refdes, [])
        for pin in view.pins:
            if not pin.bus:
                scalar_pin_keys.add((occ_path[-2], instance.key, pin.id))
            if pin.position in excluded_positions:
                continue
            inst_ov = inst_pin_ov.get(pin.id)
            effective_name = (
                inst_ov.name if inst_ov is not None and inst_ov.name is not None else pin.name
            )
            member_indices: tuple[int | None, ...] = (
                tuple(range(len(Bus.parse(effective_name).members))) if pin.bus else (None,)
            )
            for member_idx in member_indices:
                number = hierarchy.terminal_fields(
                    pin,
                    member_idx,
                    instance_override=inst_ov,
                    occurrence_pins=occ_override.pins if occ_override is not None else (),
                    mapping_number=mapping_numbers.get(pin.position),
                ).number
                if number is None:
                    label = f"{pin.id}[{member_idx}]" if member_idx is not None else pin.id
                    unmapped_pins.append(label)
                    continue
                if number:
                    pins.add(number)

    brd_components = {comp.refdes: comp for comp in board.placement.components}
    missing_on_board = sorted(set(sch_pins) - set(brd_components))
    if missing_on_board:
        raise PlainEDAError(
            "PROJECT_COMPONENT_MISMATCH",
            f"Components in Schematic missing from Board: {', '.join(missing_on_board)}.",
            str(project.path),
        )
    missing_in_sch = sorted(set(brd_components) - set(sch_pins))
    if missing_in_sch:
        raise PlainEDAError(
            "PROJECT_COMPONENT_MISMATCH",
            f"Components in Board missing from Schematic: {', '.join(missing_in_sch)}.",
            str(project.path),
        )

    definitions = {defn.id.value: defn for defn in board.footprints}
    for refdes in sorted(sch_pins):
        brd_comp = brd_components[refdes]
        sch_fp = sch_footprints.get(refdes, "")
        if not sch_fp:
            occ_path = sch_component_occurrences[refdes]
            page_id = occ_path[-2]
            page = next(page for page in schematic.pages if page.id == page_id)
            instance_index = next(
                index
                for index, instance in enumerate(page.instances)
                if instance.key == occ_path[-1]
            )
            location = _project_instance_location(graph, schematic_path, page_id, instance_index)
            raise PlainEDAError(
                "PROJECT_FOOTPRINT_REQUIRED",
                f"Component {refdes} at occurrence {canonical_json(occ_path)} has no selected "
                f"Footprint; the Board placement uses {brd_comp.footprint!r}. Declare the "
                "intended package in the instance `PCB Footprint` or `footprint` property, or "
                "in the Symbol `footprint` field.",
                location,
                "Assign a nonblank Footprint selection to this assembled component.",
            )
        if sch_fp != brd_comp.footprint:
            raise PlainEDAError(
                "PROJECT_FOOTPRINT_MISMATCH",
                f"Component {refdes} footprint mismatch: schematic={sch_fp!r}, "
                f"board={brd_comp.footprint!r}.",
                refdes,
            )
        defn = definitions[brd_comp.footprint]
        brd_pin_set = {
            pin.number
            for pin in FootprintPin.read_all(defn.footprint.section("pins"))
            if pin.kind == "NUMBERED"
        }
        sch_numbered = sch_pins[refdes]
        if sch_unmapped_pins[refdes]:
            raise PlainEDAError(
                "PROJECT_PIN_MISMATCH",
                f"Component {refdes} has unmapped non-excluded logical terminals: "
                f"{sorted(sch_unmapped_pins[refdes])}.",
                refdes,
            )
        if sch_numbered != brd_pin_set:
            raise PlainEDAError(
                "PROJECT_PIN_MISMATCH",
                f"Component {refdes} pin mismatch: schematic={sorted(sch_numbered)}, "
                f"board={sorted(brd_pin_set)}.",
                refdes,
            )

    compiled = connectivity.compile(schematic)
    flat = hierarchy.resolve(schematic, compiled)
    net_by_id = {net.id: net for net in compiled.nets}
    wired_or_named_pins = {
        (pin.page, pin.instance, pin.pin)
        for net in compiled.nets
        for pin in net.pins
        if net.wires or net.global_names or len(net.pins) >= 2 or (net.names and not pin.bus)
    } | {
        (pin_page, pin_inst, pin_id)
        for (pin_page, pin_inst, pin_id, _), net_id in compiled.bus_pin_nets.items()
        if (net := net_by_id.get(net_id)) is not None
        and (net.wires or net.global_names or net.isolated or len(net.pins) >= 2)
    }
    sch_entries: list[tuple[str, frozenset[str], set[str]]] = []
    for flat_net in flat.nets:
        primary_name = (
            flat_net.names[0]
            if flat_net.names
            else (flat_net.global_names[0] if flat_net.global_names else flat_net.id)
        )
        allowed_names = frozenset((*flat_net.names, *flat_net.global_names)) or frozenset(
            (flat_net.id,)
        )
        connected: set[str] = set()
        has_wired_or_named = bool(flat_net.global_names)
        for pin in flat_net.pins:
            if not pin.number or pin.excluded or (not pin.physical and not pin.global_):
                continue
            pin_key = (pin.page, pin.instance, pin.pin)
            if pin_key not in scalar_pin_keys:
                pin_key = (pin.page, pin.instance, pin.pin.rsplit("/member-", 1)[0])
            if pin_key in wired_or_named_pins:
                has_wired_or_named = True
            ref = occ_refdes_map.get(pin.occurrence, pin.instance)
            connected.add(f"{ref}.{pin.number}")
        if connected and (len(connected) >= 2 or has_wired_or_named):
            sch_entries.append((primary_name, allowed_names, connected))

    physical_metal_nets: set[str] = set()
    for shape in board.copper.shapes:
        if shape.net:
            physical_metal_nets.add(shape.net)
    for route in board.routing.routes:
        if route.net:
            physical_metal_nets.add(route.net)
    for via in board.routing.vias:
        if via.net:
            physical_metal_nets.add(via.net)
    for array in board.routing.via_arrays:
        if array.net:
            physical_metal_nets.add(array.net)

    brd_nets = {
        net.name: set(net.pins)
        for net in board.logical.nets
        if net.pins or net.name in physical_metal_nets
    }
    matched_indices: dict[int, str] = {}
    brd_only_nets: list[str] = []
    pin_mismatches: list[tuple[str, set[str], set[str]]] = []
    for brd_name, brd_pins in sorted(brd_nets.items()):
        folded = brd_name.casefold()
        candidates = [
            idx
            for idx, (_, allowed, _) in enumerate(sch_entries)
            if any(name.casefold() == folded for name in allowed)
        ]
        if len(candidates) > 1:
            raise PlainEDAError(
                "PROJECT_CONNECTIVITY_MISMATCH",
                f"Ambiguous schematic net name {brd_name!r} maps to multiple disconnected nets.",
                brd_name,
            )
        if not candidates:
            brd_only_nets.append(brd_name)
            continue
        idx = candidates[0]
        if idx in matched_indices:
            raise PlainEDAError(
                "PROJECT_CONNECTIVITY_MISMATCH",
                f"Multiple board nets ({matched_indices[idx]!r}, {brd_name!r}) map to the same "
                "schematic net.",
                brd_name,
            )
        matched_indices[idx] = brd_name
        sch_pins_set = sch_entries[idx][2]
        if sch_pins_set != brd_pins:
            pin_mismatches.append((brd_name, sch_pins_set, brd_pins))

    sch_only_nets = sorted(
        primary for idx, (primary, _, _) in enumerate(sch_entries) if idx not in matched_indices
    )
    if sch_only_nets or brd_only_nets:
        raise PlainEDAError(
            "PROJECT_CONNECTIVITY_MISMATCH",
            f"Net mismatch between Schematic and Board: "
            f"schematic_only={sch_only_nets}, board_only={sorted(brd_only_nets)}.",
            str(project.path),
        )
    if pin_mismatches:
        from plaineda.project.validation import pin_mismatch_remedy

        net_name, sch_set, brd_set = pin_mismatches[0]
        raise PlainEDAError(
            "PROJECT_CONNECTIVITY_MISMATCH",
            f"Net {net_name!r} pin mismatch: schematic={sorted(sch_set)}, board={sorted(brd_set)}.",
            net_name,
            pin_mismatch_remedy(
                graph,
                schematic,
                schematic_path,
                board_path,
                flat,
                occ_refdes_map,
                net_name,
                sch_set,
                brd_set,
            ),
        )

    report = table(
        freeze(
            {
                "domain": "project",
                "project": project.name,
                "schematic": str(schematic_path),
                "board": str(board_path),
                "components": len(brd_components),
                "nets": len(brd_nets),
                "valid": True,
            }
        )
    )

    graph.snapshot().verify()
    return CapturedProject(
        project,
        schematic,
        board,
        schematic_path,
        board_path,
        tuple(occ_refdes_map.items()),
        flat,
        report,
    )
