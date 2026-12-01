"""Publish editable Analysis starters without resolving their placeholder inputs."""

from pathlib import Path

from plaineda.analysis.reference import provide
from plaineda.application import Context, Result
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, sequence, table, text
from plaineda.core.source_reference import ReferenceRequest
from plaineda.core.transactions import Publication


def kinds() -> tuple[str, ...]:
    """Return the editable kinds advertised by the Analysis reference."""
    return tuple(text(value) for value in sequence(provide(ReferenceRequest()).require("sections")))


def create(kind: str, output: Path | None, context: Context) -> Result:
    """Create one UTF-8 source, refusing an occupied or guarded destination."""
    if kind not in kinds():
        raise PlainEDAError("UNKNOWN_SECTION", "Choose a supported analysis kind or model.", kind)
    document = provide(ReferenceRequest(blank=kind))
    destination = (output if output is not None else Path(f"{kind}.toml")).absolute()
    context.writable(destination)

    def check(candidate: Path) -> None:
        # Starters deliberately contain unresolved engineer-supplied locators and identities.
        if load(candidate) != document:
            raise PlainEDAError(
                "STARTER_CHANGED", "The staged starter differs from its definition."
            )

    with Publication(destination, context.state(destination)) as publication:
        publication.staged.write_bytes(dumps(document).encode("utf-8"))
        publication.commit(check)
    return Result(destination, table(freeze({"path": str(destination), "created": True})))
