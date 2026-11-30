"""Immutable external bitmap assets and authored image placement."""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, sequence, table, text
from plaineda.core.geometry import Point
from plaineda.core.source_graph import SourceGraph
from plaineda.core.values import number


@dataclass(frozen=True)
class Bitmap:
    locator: str
    content: bytes
    width: int
    height: int

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.content).hexdigest()

    @classmethod
    def decode(cls, content: bytes, locator: str = "") -> Bitmap:
        """Validate the BMP file and its pixel storage, without interpreting XML as an asset."""
        if len(content) < 54 or len(content) > 64 * 1024 * 1024 or content[:2] != b"BM":
            raise PlainEDAError("INVALID_IMAGE_ASSET", "Expected a bounded Windows BMP image.")
        size, offset, header = struct.unpack_from("<I4xII", content, 2)
        if size != len(content) or header < 40 or 14 + header > offset or offset > size:
            raise PlainEDAError("INVALID_IMAGE_ASSET", "Invalid BMP file/header length.")
        width, height, planes, depth, compression = struct.unpack_from("<iiHHI", content, 18)
        if width <= 0 or not height or planes != 1 or depth not in (1, 4, 8, 16, 24, 32):
            raise PlainEDAError("INVALID_IMAGE_ASSET", "Invalid BMP dimensions or pixel layout.")
        if compression not in (0, 3):
            raise PlainEDAError(
                "IMAGE_ENCODING_UNSUPPORTED",
                "Only uncompressed and bitfield BMP images are characterized.",
            )
        if compression == 3 and depth not in (16, 32):
            raise PlainEDAError("INVALID_IMAGE_ASSET", "BI_BITFIELDS requires 16- or 32-bpp BMP.")
        (colors_used,) = struct.unpack_from("<I", content, 46)
        mask_bytes = 12 if compression == 3 and header == 40 else 0
        palette_entries = colors_used if colors_used else (1 << depth if depth in (1, 4, 8) else 0)
        if 14 + header + mask_bytes + palette_entries * 4 > offset:
            raise PlainEDAError(
                "INVALID_IMAGE_ASSET", "BMP header/masks/palette exceed pixel offset."
            )
        stride = ((width * depth + 31) // 32) * 4
        if offset + stride * abs(height) > size:
            raise PlainEDAError("INVALID_IMAGE_ASSET", "BMP pixel storage is truncated.")
        digest = hashlib.sha256(content).hexdigest()
        return cls(locator or f"assets/{digest}.bmp", content, width, abs(height))


@dataclass(frozen=True)
class Image:
    at: Point
    bounds: tuple[Point, Point]
    asset: Bitmap


AssetProvider = Callable[[Table], Bitmap]


def data(value: Image) -> Table:
    return table(
        freeze(
            {
                "at": [value.at.x, value.at.y],
                "bounds": [[point.x, point.y] for point in value.bounds],
                "asset": {
                    "ref": value.asset.locator,
                    "sha256": value.asset.digest,
                    "media_type": "image/bmp",
                },
            }
        )
    )


def state(value: Image, *, published: bool = False) -> Table:
    """Compare published image content independently of its package locator."""
    document = data(value)
    if published:
        document = document.with_field("asset", table(document.require("asset")).without("ref"))
    return document


def from_data(value: Table, provider: AssetProvider | None = None) -> Image:
    if {key for key, _ in value.entries} - {"id"} != {"at", "bounds", "asset"}:
        raise PlainEDAError("UNKNOWN_AUTHORED_FIELD", "Image requires at, bounds and asset.")
    if value.get("id") is not None:
        text(value.require("id"))

    def point(value: Value) -> Point:
        coordinates = sequence(value)
        if len(coordinates) != 2:
            raise PlainEDAError("INVALID_POINT", "Image point requires two coordinates.")
        return Point(number(coordinates[0]), number(coordinates[1]))

    bounds = sequence(value.require("bounds"))
    if len(bounds) != 2:
        raise PlainEDAError("INVALID_BOUNDS", "Image bounds require two points.")
    if provider is None:
        raise PlainEDAError(
            "UNRESOLVED_IMAGE_ASSET", "Resolve the image through its declaring source."
        )
    return Image(
        point(value.require("at")),
        (point(bounds[0]), point(bounds[1])),
        provider(table(value.require("asset"))),
    )


def provider(graph: SourceGraph, owner: Path) -> AssetProvider:
    def load(value: Table) -> Bitmap:
        if {key for key, _ in value.entries} != {"ref", "sha256", "media_type"} or value.get(
            "media_type"
        ) != "image/bmp":
            raise PlainEDAError(
                "INVALID_IMAGE_ASSET", "Declare a BMP reference and SHA-256 digest."
            )
        path = graph.locator(text(value.require("ref")), graph.field_owner(value, "ref", owner))
        graph.record(str(graph.field_owner(value, "ref", owner)), str(path), "asset")
        result = Bitmap.decode(
            graph.read_bytes(path, limit=64 * 1024 * 1024), text(value.require("ref"))
        )
        if result.digest != text(value.require("sha256")):
            raise PlainEDAError(
                "IMAGE_DIGEST_MISMATCH",
                "The image asset differs from its declared digest.",
                str(path),
            )
        return result

    return load


def publish(value: Image, owner: Path, assets: Path) -> Image:
    assets.mkdir(parents=True, exist_ok=True)
    target = assets / (value.asset.digest + ".bmp")
    if target.is_file() and target.read_bytes() != value.asset.content:
        raise PlainEDAError("IMAGE_DIGEST_MISMATCH", "Conflicting published bitmap.")
    target.write_bytes(value.asset.content)
    import os

    locator = Path(os.path.relpath(target, owner.parent)).as_posix()
    return replace(value, asset=replace(value.asset, locator=locator))
