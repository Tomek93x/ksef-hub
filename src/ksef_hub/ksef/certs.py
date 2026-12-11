"""Signing certificates for KSeF authentication (XAdES).

On the TEST environment KSeF accepts self-signed certificates that mimic qualified ones
(docs: auth/podpis-xades.md, auth/testowe-certyfikaty-i-podpisy-xades.md): a personal
certificate carries the NIP in ``serialNumber`` as ``TINPL-<NIP>``; a company seal carries it in
``organizationIdentifier`` as ``VATPL-<NIP>``. On DEMO/PROD only qualified certificates or a
KSeF certificate (issued by KSeF itself) work; both are loaded with :func:`load_pem`.
"""

import datetime as dt
import secrets
from dataclasses import dataclass

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID

SigningKey = rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey


@dataclass(frozen=True)
class SigningCredentials:
    certificate: x509.Certificate
    private_key: SigningKey

    def __repr__(self) -> str:  # never print the key
        return f"SigningCredentials(subject={self.certificate.subject.rfc4514_string()!r})"

    def cert_pem(self) -> bytes:
        return self.certificate.public_bytes(serialization.Encoding.PEM)

    def key_pem(self, password: bytes | None = None) -> bytes:
        algorithm: serialization.KeySerializationEncryption = (
            serialization.BestAvailableEncryption(password)
            if password
            else serialization.NoEncryption()
        )
        return self.private_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, algorithm
        )


def _self_signed(subject: x509.Name, key: SigningKey, days: int) -> x509.Certificate:
    now = dt.datetime.now(dt.UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        # 63-bit serial: plenty for self-signed test certificates, and it stays within the
        # integer size libxml2-based XML Signature schema validators accept.
        .serial_number(secrets.randbits(63) | 1)
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=True,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )


def _new_key(kind: str) -> SigningKey:
    if kind == "ec":
        return ec.generate_private_key(ec.SECP256R1())
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def self_signed_person(
    nip: str,
    given_name: str = "Jan",
    surname: str = "Testowy",
    *,
    key_type: str = "rsa",
    days: int = 365,
) -> SigningCredentials:
    """A TEST-only personal certificate identifying its holder by NIP (``TINPL-<NIP>``)."""
    key = _new_key(key_type)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.GIVEN_NAME, given_name),
            x509.NameAttribute(NameOID.SURNAME, surname),
            x509.NameAttribute(NameOID.SERIAL_NUMBER, f"TINPL-{nip}"),
            x509.NameAttribute(NameOID.COMMON_NAME, f"{given_name} {surname}"),
            x509.NameAttribute(NameOID.COUNTRY_NAME, "PL"),
        ]
    )
    return SigningCredentials(_self_signed(subject, key, days), key)


def self_signed_seal(
    nip: str, organization: str, *, key_type: str = "rsa", days: int = 365
) -> SigningCredentials:
    """A TEST-only company seal (``organizationIdentifier = VATPL-<NIP>``)."""
    key = _new_key(key_type)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, organization),
            x509.NameAttribute(NameOID.ORGANIZATION_IDENTIFIER, f"VATPL-{nip}"),
            x509.NameAttribute(NameOID.COMMON_NAME, organization),
            x509.NameAttribute(NameOID.COUNTRY_NAME, "PL"),
        ]
    )
    return SigningCredentials(_self_signed(subject, key, days), key)


def load_pem(cert_pem: bytes, key_pem: bytes, password: bytes | None = None) -> SigningCredentials:
    certificate = x509.load_pem_x509_certificate(cert_pem)
    key = serialization.load_pem_private_key(key_pem, password=password)
    if not isinstance(key, rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey):
        raise ValueError("Only RSA and EC private keys can sign XAdES for KSeF")
    return SigningCredentials(certificate, key)
