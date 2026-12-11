"""Fictional companies for the demo. Names are made up; NIPs are random numbers with a valid
checksum (generated once with a fixed seed), as the KSeF TEST environment requires."""

import random
from dataclasses import dataclass
from decimal import Decimal

from ksef_hub.domain.invoice import Party, VatRate
from ksef_hub.domain.nip import random_test_nip

_rng = random.Random(20261211)


@dataclass(frozen=True)
class Company:
    name: str
    nip: str
    street: str
    city: str
    bank_account: str | None = None

    def party(self) -> Party:
        return Party(
            name=self.name, nip=self.nip, address_line1=self.street, address_line2=self.city
        )


@dataclass(frozen=True)
class Product:
    name: str
    unit: str
    price: Decimal
    rate: VatRate


DEMO_COMPANY = Company(
    "Pixel Forge Sp. z o.o.",
    random_test_nip(_rng),
    "ul. Kodowa 12",
    "00-950 Warszawa",
    "61109010140000071219812874",
)

CUSTOMERS = [
    Company("Zielony Ogród S.A.", random_test_nip(_rng), "ul. Lipowa 4", "30-001 Kraków"),
    Company("Bistro Pod Mostem s.c.", random_test_nip(_rng), "ul. Rzeczna 8", "80-001 Gdańsk"),
    Company(
        "Hurtownia Kwadrat Sp. z o.o.", random_test_nip(_rng), "al. Prosta 101", "60-001 Poznań"
    ),
    Company("Atelier Nowak", random_test_nip(_rng), "ul. Malarska 3/5", "50-001 Wrocław"),
]

SUPPLIERS = [
    Company(
        "Chmura Plus Sp. z o.o.",
        random_test_nip(_rng),
        "ul. Serwerowa 1",
        "02-001 Warszawa",
        "27114020040000300201355387",
    ),
    Company(
        "Biuro Rachunkowe Saldo",
        random_test_nip(_rng),
        "ul. Bilansowa 7",
        "90-001 Łódź",
        "83101010230000261395100000",
    ),
    Company(
        "Papiernik Hurt S.A.",
        random_test_nip(_rng),
        "ul. Biurowa 22",
        "40-001 Katowice",
        "49102028920000510203858466",
    ),
]

SERVICES = [
    Product("Wdrożenie modułu raportowego", "h", Decimal("180.00"), VatRate.R23),
    Product(
        "Utrzymanie aplikacji (abonament miesięczny)", "mies.", Decimal("2400.00"), VatRate.R23
    ),
    Product("Szkolenie z obsługi systemu", "szt.", Decimal("1500.00"), VatRate.R23),
    Product("Projekt graficzny interfejsu", "h", Decimal("160.00"), VatRate.R23),
    Product("Licencja na oprogramowanie", "szt.", Decimal("990.00"), VatRate.R23),
]

SUPPLIER_PRODUCTS = {
    SUPPLIERS[0].nip: [
        Product("Serwer wirtualny 4 vCPU (miesiąc)", "mies.", Decimal("320.00"), VatRate.R23),
        Product("Kopia zapasowa 500 GB", "mies.", Decimal("45.00"), VatRate.R23),
    ],
    SUPPLIERS[1].nip: [
        Product("Obsługa księgowa", "mies.", Decimal("850.00"), VatRate.R23),
    ],
    SUPPLIERS[2].nip: [
        Product("Papier ksero A4 (ryza)", "szt.", Decimal("18.50"), VatRate.R23),
        Product("Kalendarz książkowy", "szt.", Decimal("42.00"), VatRate.R5),
        Product("Kawa ziarnista 1 kg", "szt.", Decimal("64.00"), VatRate.R5),
    ],
}
