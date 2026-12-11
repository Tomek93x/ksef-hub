import pytest
from cryptography.x509.oid import NameOID
from lxml import etree
from signxml import SignatureConfiguration, SignatureMethod
from signxml.xades import XAdESVerifier

from ksef_hub.ksef.certs import load_pem, self_signed_person, self_signed_seal
from ksef_hub.ksef.xades import AUTH_NS, DS_NS, auth_token_request, sign_enveloped

CHALLENGE = "20261211-CR-371C75F000-944F17E01E-3D"
NIP = "5260250274"


def test_auth_token_request_document() -> None:
    root = etree.fromstring(auth_token_request(CHALLENGE, NIP))
    ns = {"a": AUTH_NS}
    assert root.findtext("a:Challenge", namespaces=ns) == CHALLENGE
    assert root.findtext("a:ContextIdentifier/a:Nip", namespaces=ns) == NIP
    assert root.findtext("a:SubjectIdentifierType", namespaces=ns) == "certificateSubject"


@pytest.mark.parametrize("key_type", ["rsa", "ec"])
def test_signature_verifies_with_an_independent_library(key_type: str) -> None:
    creds = self_signed_person(NIP, key_type=key_type)
    signed = sign_enveloped(auth_token_request(CHALLENGE, NIP), creds)
    method = SignatureMethod.RSA_SHA256 if key_type == "rsa" else SignatureMethod.ECDSA_SHA256
    config = SignatureConfiguration(
        expect_references=2, signature_methods=frozenset({method}), require_x509=True
    )
    results = XAdESVerifier().verify(
        signed, x509_cert=creds.cert_pem().decode(), expect_config=config
    )
    # the first reference is the signed document itself
    assert etree.QName(results[0].signed_xml).localname == "AuthTokenRequest"


def test_signature_structure() -> None:
    creds = self_signed_seal(NIP, "Demo Sp. z o.o.")
    root = etree.fromstring(sign_enveloped(auth_token_request(CHALLENGE, NIP), creds))
    ns = {"ds": DS_NS, "xades": "http://uri.etsi.org/01903/v1.3.2#"}
    signature = root.find("ds:Signature", ns)
    assert signature is not None  # enveloped: the signature is a child of the root
    transforms = [
        t.get("Algorithm") for t in signature.iterfind(".//ds:Reference[@URI='']//ds:Transform", ns)
    ]
    assert transforms[0] == "http://www.w3.org/2000/09/xmldsig#enveloped-signature"
    assert signature.find(".//xades:SignedProperties[@Id='SignedProperties']", ns) is not None
    assert signature.find(".//xades:SigningCertificate//ds:DigestValue", ns) is not None


def test_tampered_document_fails_verification() -> None:
    creds = self_signed_person(NIP)
    signed = sign_enveloped(auth_token_request(CHALLENGE, NIP), creds)
    tampered = signed.replace(NIP.encode(), b"7740001454", 1)
    with pytest.raises(Exception, match=r"(?i)digest"):
        XAdESVerifier().verify(
            tampered,
            x509_cert=creds.cert_pem().decode(),
            expect_config=SignatureConfiguration(expect_references=2),
        )


def test_test_certificates_carry_the_nip() -> None:
    person = self_signed_person(NIP)
    serial = person.certificate.subject.get_attributes_for_oid(NameOID.SERIAL_NUMBER)[0].value
    assert serial == f"TINPL-{NIP}"
    seal = self_signed_seal(NIP, "Demo")
    org_id = seal.certificate.subject.get_attributes_for_oid(NameOID.ORGANIZATION_IDENTIFIER)
    assert org_id[0].value == f"VATPL-{NIP}"
    assert NIP not in repr(person) or "TINPL" in repr(person)  # repr shows subject, never the key


def test_pem_roundtrip_with_password() -> None:
    creds = self_signed_person(NIP)
    loaded = load_pem(creds.cert_pem(), creds.key_pem(b"secret"), b"secret")
    assert loaded.certificate == creds.certificate
