"""Ephemeral handles for one in-process Artwork build or observation."""

from plaineda.footprint.artwork import Entity


def handle(entity: Entity) -> str:
    """Return a process-local table key; it is never written to source or native state."""
    return f"artwork:runtime:{id(entity):x}"
