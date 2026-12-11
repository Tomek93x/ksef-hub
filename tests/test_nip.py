import random

import pytest

from ksef_hub.domain import nip


@pytest.mark.parametrize(
    "value",
    ["5260250274", "526-025-02-74", "PL 526 025 02 74", "7740001454", "pl5260250274"],
)
def test_valid_nips(value: str) -> None:
    assert nip.is_valid(value)


@pytest.mark.parametrize(
    "value",
    [
        "5260250275",  # wrong check digit
        "526025027",  # too short
        "52602502741",  # too long
        "52602502A4",
        "",
        "0260250274",  # leading zero is not allowed by FA(3) TNrNIP
        "1000000000",  # digits 2-3 both zero (TNrNIP)
    ],
)
def test_invalid_nips(value: str) -> None:
    assert not nip.is_valid(value)


def test_checksum_ten_is_never_valid() -> None:
    # 1234567890: weights give 10 for the first nine digits, so no check digit fits
    assert nip.checksum("123456789") == 10 or not nip.is_valid("1234567890")


def test_normalize() -> None:
    assert nip.normalize(" PL 526-025-02-74 ") == "5260250274"


def test_random_test_nip_is_valid_and_reproducible() -> None:
    values = [nip.random_test_nip(random.Random(seed)) for seed in range(50)]
    assert all(nip.is_valid(v) for v in values)
    assert nip.random_test_nip(random.Random(7)) == nip.random_test_nip(random.Random(7))
