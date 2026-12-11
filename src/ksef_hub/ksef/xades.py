"""Enveloped XAdES-BES signature of the ``AuthTokenRequest`` document.

KSeF accepts enveloped or enveloping signatures (never detached), exclusive C14N transforms,
RSA-SHA256 (PKCS#1 v1.5, >= 2048 bits) or ECDSA-SHA256 (>= 256 bits, ``r || s`` encoding)
and SHA-256 digests (docs: auth/podpis-xades.md). The structure mirrors the Ministry's reference
client (``SignatureService`` in ksef-client-csharp): one reference to the whole document with
the enveloped-signature transform and one to ``SignedProperties``.

The signature is built in place first and the digests are computed afterwards, so that the
canonical form of ``SignedProperties`` is the one the verifier sees in the final document.
"""

import base64
import datetime as dt
import hashlib

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.serialization import Encoding
from lxml import etree

from ksef_hub.ksef.certs import SigningCredentials

DS_NS = "http://www.w3.org/2000/09/xmldsig#"
XADES_NS = "http://uri.etsi.org/01903/v1.3.2#"
EXC_C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"
ENVELOPED = "http://www.w3.org/2000/09/xmldsig#enveloped-signature"
SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"
RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
ECDSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#ecdsa-sha256"
SIGNED_PROPERTIES_TYPE = "http://uri.etsi.org/01903#SignedProperties"

SIGNATURE_ID = "Signature"
SIGNED_PROPERTIES_ID = "SignedProperties"


def _ds(tag: str) -> str:
    return f"{{{DS_NS}}}{tag}"


def _xades(tag: str) -> str:
    return f"{{{XADES_NS}}}{tag}"


def _c14n(element: etree._Element) -> bytes:
    return bytes(etree.tostring(element, method="c14n", exclusive=True, with_comments=False))


def _digest(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")


def _reference(
    parent: etree._Element, uri: str, transforms: list[str], ref_type: str | None = None
) -> etree._Element:
    reference = etree.SubElement(parent, _ds("Reference"), URI=uri)
    if ref_type:
        reference.set("Type", ref_type)
    transforms_el = etree.SubElement(reference, _ds("Transforms"))
    for algorithm in transforms:
        etree.SubElement(transforms_el, _ds("Transform"), Algorithm=algorithm)
    etree.SubElement(reference, _ds("DigestMethod"), Algorithm=SHA256)
    etree.SubElement(reference, _ds("DigestValue"))
    return reference


def _sign_bytes(data: bytes, credentials: SigningCredentials) -> bytes:
    key = credentials.private_key
    if isinstance(key, rsa.RSAPrivateKey):
        return key.sign(data, padding.PKCS1v15(), hashes.SHA256())
    der = key.sign(data, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    size = (key.curve.key_size + 7) // 8
    return r.to_bytes(size, "big") + s.to_bytes(size, "big")


def sign_enveloped(
    xml: bytes, credentials: SigningCredentials, *, signing_time: dt.datetime | None = None
) -> bytes:
    """Return ``xml`` with an enveloped XAdES-BES signature appended to its root element."""
    parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False, no_network=True)
    root = etree.fromstring(xml, parser)
    cert = credentials.certificate
    is_rsa = isinstance(credentials.private_key, rsa.RSAPrivateKey)
    when = (signing_time or dt.datetime.now(dt.UTC)) - dt.timedelta(minutes=1)

    signature = etree.SubElement(root, _ds("Signature"), Id=SIGNATURE_ID, nsmap={"ds": DS_NS})
    signed_info = etree.SubElement(signature, _ds("SignedInfo"))
    etree.SubElement(signed_info, _ds("CanonicalizationMethod"), Algorithm=EXC_C14N)
    etree.SubElement(
        signed_info, _ds("SignatureMethod"), Algorithm=RSA_SHA256 if is_rsa else ECDSA_SHA256
    )
    doc_ref = _reference(signed_info, "", [ENVELOPED, EXC_C14N])
    props_ref = _reference(
        signed_info, f"#{SIGNED_PROPERTIES_ID}", [EXC_C14N], SIGNED_PROPERTIES_TYPE
    )
    signature_value = etree.SubElement(signature, _ds("SignatureValue"))
    key_info = etree.SubElement(signature, _ds("KeyInfo"))
    x509_data = etree.SubElement(key_info, _ds("X509Data"))
    etree.SubElement(x509_data, _ds("X509Certificate")).text = base64.b64encode(
        cert.public_bytes(Encoding.DER)
    ).decode("ascii")

    obj = etree.SubElement(signature, _ds("Object"))
    qualifying = etree.SubElement(
        obj, _xades("QualifyingProperties"), Target=f"#{SIGNATURE_ID}", nsmap={"xades": XADES_NS}
    )
    signed_props = etree.SubElement(qualifying, _xades("SignedProperties"), Id=SIGNED_PROPERTIES_ID)
    sig_props = etree.SubElement(signed_props, _xades("SignedSignatureProperties"))
    etree.SubElement(sig_props, _xades("SigningTime")).text = when.isoformat(timespec="seconds")
    cert_el = etree.SubElement(
        etree.SubElement(sig_props, _xades("SigningCertificate")), _xades("Cert")
    )
    cert_digest = etree.SubElement(cert_el, _xades("CertDigest"))
    etree.SubElement(cert_digest, _ds("DigestMethod"), Algorithm=SHA256)
    etree.SubElement(cert_digest, _ds("DigestValue")).text = base64.b64encode(
        cert.fingerprint(hashes.SHA256())
    ).decode("ascii")
    issuer_serial = etree.SubElement(cert_el, _xades("IssuerSerial"))
    etree.SubElement(issuer_serial, _ds("X509IssuerName")).text = cert.issuer.rfc4514_string()
    etree.SubElement(issuer_serial, _ds("X509SerialNumber")).text = str(cert.serial_number)

    # Reference 1: the whole document without the signature (enveloped transform).
    unsigned = etree.fromstring(etree.tostring(root), parser)
    for sig in unsigned.findall(_ds("Signature")):
        unsigned.remove(sig)
    doc_ref.find(_ds("DigestValue")).text = _digest(_c14n(unsigned))
    # Reference 2: SignedProperties as it sits in the final tree.
    props_ref.find(_ds("DigestValue")).text = _digest(_c14n(signed_props))

    signature_value.text = base64.b64encode(_sign_bytes(_c14n(signed_info), credentials)).decode(
        "ascii"
    )
    return bytes(etree.tostring(root, xml_declaration=True, encoding="utf-8"))


AUTH_NS = "http://ksef.mf.gov.pl/auth/token/2.0"


def auth_token_request(challenge: str, nip: str, subject_type: str = "certificateSubject") -> bytes:
    """Unsigned ``AuthTokenRequest`` (schema auth v2.0) for a NIP context."""
    root = etree.Element(f"{{{AUTH_NS}}}AuthTokenRequest", nsmap={None: AUTH_NS})
    etree.SubElement(root, f"{{{AUTH_NS}}}Challenge").text = challenge
    context = etree.SubElement(root, f"{{{AUTH_NS}}}ContextIdentifier")
    etree.SubElement(context, f"{{{AUTH_NS}}}Nip").text = nip
    etree.SubElement(root, f"{{{AUTH_NS}}}SubjectIdentifierType").text = subject_type
    return bytes(etree.tostring(root, xml_declaration=True, encoding="utf-8"))
