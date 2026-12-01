"""Format the source reference provided by a registered domain."""

from __future__ import annotations

import argparse

from plaineda.application import registry
from plaineda.core.document import canonical_json, dumps, sequence, text
from plaineda.core.source_reference import ReferenceRequest


def run(args: argparse.Namespace) -> int:
    application = registry()
    value = application.reference(
        args.domain, ReferenceRequest(args.schema, args.blank, getattr(args, "format", None))
    )
    if args.schema or args.json:
        print(canonical_json(value))
    elif args.blank:
        print(dumps(value), end="")
    else:
        sections = ", ".join(text(item) for item in sequence(value.require("sections")))
        print(f"{args.domain.capitalize()} sources: {sections}")
        print(
            "Use --blank SECTION for a minimal source, --schema SECTION for its structure; "
            "inspect SOURCE shows resolved defaults."
        )
    return 0
