"""Decode/encode Capture Bitmap payloads as ordinary external BMP assets."""

import base64
import binascii
import xml.etree.ElementTree as ET

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.capture.xml import Reader, element
from plaineda.symbol.images import Bitmap, Image


def read(node: ET.Element) -> Image:
    reader = Reader(node)
    at = reader.point("locX", "locY")
    bounds = (reader.point("x1", "y1"), reader.point("x2", "y2"))
    try:
        payload = base64.b64decode(reader.text("val"), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PlainEDAError("INVALID_IMAGE_ASSET", "Invalid native image encoding.") from exc
    reader.text("dbId")
    reader.finish()
    return Image(at, bounds, Bitmap.decode(payload))


def write(parent: ET.Element, value: Image, *, tag: str = "Bitmap") -> None:
    element(
        parent,
        tag,
        locX=value.at.x,
        locY=value.at.y,
        x1=value.bounds[0].x,
        y1=value.bounds[0].y,
        x2=value.bounds[1].x,
        y2=value.bounds[1].y,
        val=base64.b64encode(value.asset.content).decode("ascii"),
    )
