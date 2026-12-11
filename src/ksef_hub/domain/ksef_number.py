"""KSeF invoice number: ``NIP-YYYYMMDD-XXXXXXXXXXXX-CC`` (35 characters).

The last two characters are a CRC-8 (polynomial 0x07, initial value 0x00) of the first
32 characters, in upper-case hex (docs: faktury/numer-ksef.md).
"""

import datetime as dt
import re

_PATTERN = re.compile(r"\d{10}-\d{8}-[0-9A-F]{12}-[0-9A-F]{2}")


def crc8(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def is_valid(number: str) -> bool:
    if len(number) != 35 or not _PATTERN.fullmatch(number):
        return False
    return f"{crc8(number[:32].encode('ascii')):02X}" == number[33:]


def make(nip: str, day: dt.date, technical: str) -> str:
    """Build a number with a valid checksum (used by the KSeF simulator)."""
    if len(technical) != 12:
        raise ValueError("technical part must have 12 hex characters")
    body = f"{nip}-{day:%Y%m%d}-{technical.upper()}"
    return f"{body}-{crc8(body.encode('ascii')):02X}"
