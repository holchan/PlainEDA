"""Certify the zero-error terminal retrace removed by native line creation."""

from decimal import localcontext

from plaineda.footprint.artwork import Line, Path


def terminal_retrace(source: Path) -> Path:
    """Only remove a final line wholly contained in its immediate predecessor.

    The fixed-width painted set is identical. The source traversal is retained
    separately in the owned, independently checked exact-geometry carrier.
    Electrical paths and area boundaries must not use this projection.
    """
    if source.closed or len(source.segments) < 2:
        return source
    if not all(isinstance(segment, Line) for segment in source.segments):
        return source
    previous, final = source.segments[-2:]
    assert isinstance(previous, Line) and isinstance(final, Line)
    with localcontext() as context:
        context.prec = 1024
        dx, dy = previous.end.x - previous.start.x, previous.end.y - previous.start.y
        ex, ey = final.end.x - previous.start.x, final.end.y - previous.start.y
        length = dx * dx + dy * dy
        along = ex * dx + ey * dy
        contained = (
            final.start == previous.end
            and length > 0
            and 0 <= along < length
            and dx * ey == dy * ex
        )
    return Path(source.segments[:-1]) if contained else source
