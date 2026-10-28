"""Present observed native inventory without mistaking it for canonical extraction."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from plaineda.core.document import Table, freeze, load, sequence, table, text
from plaineda.native.allegro.attachment_reader import Attachment
from plaineda.native.allegro.observation import Observation


def report(
    observation: Observation,
    source: Path,
    diagnostics: Path,
    *,
    attachments: tuple[Attachment, ...] | None = None,
) -> Table:
    kinds = Counter(str(item.attributes.get("objType")) for item in observation.objects)
    figures = Counter(
        str(item.attributes.get("figureName"))
        for item in observation.objects
        if item.attributes.get("objType") == "pad"
    )
    inventory = dict(observation.inventory)
    profile = load(Path(__file__).parent / "profiles/footprint-25.1.toml")
    execution = load(Path(__file__).parent / "support.toml")
    result = table(
        freeze(
            {
                "format": "allegro-dra",
                "path": str(source.resolve()),
                "design_type": list(observation.design_type),
                "canonical_extraction": False,
                "objects": dict(sorted(kinds.items())),
                "pad_figures": dict(sorted(figures.items())),
                "parameter_records": len(observation.parameters),
                "text_blocks": sum(
                    name.startswith("paramTextBlock:") for name, _ in observation.parameters
                ),
                "selected_objects": len(observation.selected),
                "inventories": list(inventory),
                "diagnostics": str(diagnostics),
                "native_build": {
                    "profile": text(profile.require("characterized_release")),
                    "implementation": text(execution.require("implementation")),
                    "domains": list(sequence(execution.require("build_domains"))),
                    "artwork_kinds": list(sequence(execution.require("build_artwork_kinds"))),
                    "limitations": list(sequence(execution.require("limitations"))),
                },
            }
        )
    )
    if attachments is not None:
        result = result.with_field("attachments", tuple(item.document() for item in attachments))
        result = result.with_field("attachment_classification_complete", False)
    return result
