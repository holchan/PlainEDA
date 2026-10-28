"""Small RGB images with known bytes for asset round trips."""

import struct


def bitmap(red: int = 255, green: int = 0, blue: int = 0) -> bytes:
    return (
        b"BM"
        + struct.pack("<IHHI", 58, 0, 0, 54)
        + struct.pack("<IiiHHIIiiII", 40, 1, 1, 1, 24, 0, 4, 0, 0, 0, 0)
        + bytes((blue, green, red, 0))
    )


def native_bitmap(red: int = 255, green: int = 0, blue: int = 0) -> bytes:
    """Capture's saved, uncompressed 32-bit DIB representation, with known pixel bytes."""
    return (
        b"BM"
        + struct.pack("<IHHI", 310, 0, 0, 54)
        + struct.pack("<IiiHHIIiiII", 40, 8, 8, 1, 32, 0, 0, 3780, 3780, 0, 0)
        + bytes((blue, green, red, 0)) * 64
    )
