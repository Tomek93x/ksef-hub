"""Validation of FA(3) and UPO documents against the official XSD files.

The schemas in ``schemas/`` are copied unchanged from the Ministry of Finance repository
CIRFMF/ksef-api (``faktury/schemy/FA``, commit 5e35900, 2026-12-07). The FA(3) schema imports
its base types by an absolute ``http://crd.gov.pl/...`` URL; a resolver maps it to the local
copy, so validation never touches the network.
"""

from dataclasses import dataclass
from functools import cache
from importlib import resources
from pathlib import Path

from lxml import etree

FA3_NAMESPACE = "http://crd.gov.pl/wzor/2025/06/25/13775/"
FA3_SCHEMA_FILE = "schemat_FA(3)_v1-0E.xsd"
_SCHEMA_DIR = Path(str(resources.files("ksef_hub.fa3") / "schemas"))
_REMOTE_PREFIX = "http://crd.gov.pl/xml/schematy/dziedzinowe/mf/2022/01/05/eD/DefinicjeTypy/"


class _LocalResolver(etree.Resolver):  # type: ignore[misc]
    def resolve(self, system_url: str, public_id: str, context: object) -> object:
        if system_url.startswith(_REMOTE_PREFIX):
            local = _SCHEMA_DIR / system_url.removeprefix(_REMOTE_PREFIX)
            return self.resolve_filename(str(local), context)
        return None


@dataclass(frozen=True)
class SchemaError:
    line: int
    message: str


def _load(name: str) -> etree.XMLSchema:
    parser = etree.XMLParser(no_network=True, resolve_entities=False)
    parser.resolvers.add(_LocalResolver())
    doc = etree.parse(str(_SCHEMA_DIR / name), parser)
    return etree.XMLSchema(doc)


@cache
def fa3_schema() -> etree.XMLSchema:
    return _load(FA3_SCHEMA_FILE)


def _validate(schema: etree.XMLSchema, xml: bytes) -> list[SchemaError]:
    parser = etree.XMLParser(no_network=True, resolve_entities=False)
    try:
        doc = etree.fromstring(xml, parser)
    except etree.XMLSyntaxError as exc:
        return [SchemaError(exc.lineno or 0, f"Niepoprawny XML: {exc.msg}")]
    if schema.validate(doc):
        return []
    return [SchemaError(err.line, err.message) for err in schema.error_log]


def validate_fa3(xml: bytes) -> list[SchemaError]:
    """Schema errors of an FA(3) document (empty list: valid)."""
    return _validate(fa3_schema(), xml)
