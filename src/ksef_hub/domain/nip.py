"""Polish tax identification number (NIP): normalisation, checksum and test numbers."""

import random
import re

WEIGHTS = (6, 5, 7, 2, 3, 4, 5, 6, 7)
# FA(3) type TNrNIP: no leading zero, and digits 2-3 are not both zero.
_XSD_PATTERN = re.compile(r"[1-9]((\d[1-9])|([1-9]\d))\d{7}")


def normalize(value: str) -> str:
    """Digits only: strips spaces, dashes and a ``PL`` prefix (``PL 123-456-32-18``)."""
    cleaned = value.strip().upper()
    if cleaned.startswith("PL"):
        cleaned = cleaned[2:]
    return re.sub(r"[\s-]", "", cleaned)


def checksum(first_nine: str) -> int:
    return sum(int(d) * w for d, w in zip(first_nine, WEIGHTS, strict=True)) % 11


def is_valid(value: str) -> bool:
    nip = normalize(value)
    if len(nip) != 10 or not nip.isdigit():
        return False
    control = checksum(nip[:9])
    return control != 10 and control == int(nip[9]) and bool(_XSD_PATTERN.fullmatch(nip))


def random_test_nip(rng: random.Random | None = None) -> str:
    """A random NIP with a valid checksum, for the shared KSeF TEST environment."""
    rng = rng or random.Random()
    while True:
        first = str(rng.randint(1, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(8))
        control = checksum(first)
        candidate = f"{first}{control}"
        if control != 10 and is_valid(candidate):
            return candidate
